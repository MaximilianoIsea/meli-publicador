"""Monitor (Fase 6): revisa las publicaciones, guarda la serie de tiempo, alerta y propone precios.

Reglas de seguridad (pedido original):
- PRICE_AUTO_UPDATE=false por defecto: las propuestas esperan tu aprobación.
- Con PRICE_AUTO_UPDATE=true se aplica solo si la propuesta queda dentro de tus límites, el cambio
  no supera MONITOR_MAX_AUTO_CHANGE_PCT, la publicación no tiene automatización de precios de ML
  ni una promoción activa (cambiar el precio puede quitarla).
- Nada cruza los límites sin aprobación: fuera de límites solo se aplica si lo aprobás vos.
- Antes de cambiar un precio se verifica que el precio actual sea el de la propuesta: si cambió, la
  propuesta vence en lugar de pisar un cambio que hiciste en Mercado Libre.
"""

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from meli.db.models import (
    ItemSnapshot,
    Listing,
    ListingStatus,
    MonitorAlert,
    MonitoredItem,
    PriceHistory,
    PriceProposal,
    Product,
    ProposalStatus,
    utcnow,
)
from meli.db.session import as_utc
from meli.errors import MeliAPIError
from meli.monitor.api import MonitorAPI
from meli.monitor.rules import Snap, evaluate
from meli.pricing.engine import ars

log = logging.getLogger(__name__)


class MonitorError(Exception):
    pass


@dataclass
class CheckReport:
    checked: int = 0
    alerts: list[str] = field(default_factory=list)
    proposals: list[str] = field(default_factory=list)
    applied: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


class MonitorService:
    def __init__(self, sessions: sessionmaker[Session], api: MonitorAPI, *, alert_pct: float, band_pct: float,
                 max_auto_change_pct: float, no_visits_days: int, auto_update: bool):
        self._sessions = sessions
        self._api = api
        self._alert_pct = alert_pct
        self._band = band_pct / 100
        self._max_auto = max_auto_change_pct / 100
        self._no_visits_days = no_visits_days
        self._auto = auto_update

    # --- qué se monitorea ------------------------------------------------------
    def register_published(self) -> int:
        """Las publicaciones creadas por el sistema entran solas al monitoreo."""
        added = 0
        with self._sessions.begin() as session:
            for listing in session.scalars(select(Listing).where(Listing.status == ListingStatus.PUBLISHED)):
                if not listing.item_id or session.get(MonitoredItem, listing.item_id):
                    continue
                cost = (session.get(Product, listing.product_id).seller_notes or {}).get("cost")
                floor, ceiling = self._default_limits(listing.price, cost)
                session.add(MonitoredItem(item_id=listing.item_id, listing_id=listing.id, title=listing.name,
                                          permalink=listing.permalink, price_floor=floor, price_ceiling=ceiling,
                                          quality_estimate=(listing.quality or {}).get("score")))
                added += 1
        return added

    def follow(self, item_id: str) -> None:
        """Recién publicada por el sistema: entra al monitoreo y queda revisada (precio, estado, calidad)."""
        self.register_published()
        self.check(item_id)

    def adopt_account_items(self) -> list[str]:
        """Suma al monitoreo las publicaciones activas que ya tenías en la cuenta (creadas a mano)."""
        self.register_published()  # primero las del sistema: si no, se adoptarían como "creadas a mano"
        adopted = []
        for item_id in self._api.account_items("active"):
            with self._sessions() as session:
                if session.get(MonitoredItem, item_id):
                    continue
            item = self._api.item(item_id)
            price = (self._api.sale_price(item_id) or {}).get("amount") or item.get("price")
            floor, ceiling = self._default_limits(price, None)
            with self._sessions.begin() as session:
                session.add(MonitoredItem(item_id=item_id, title=item.get("title") or item.get("family_name") or item_id,
                                          permalink=item.get("permalink"), price_floor=floor, price_ceiling=ceiling))
            adopted.append(item_id)
        return adopted

    def _default_limits(self, price: float | None, cost: float | None) -> tuple[float | None, float | None]:
        if not price:
            return None, None
        floor = price * (1 - self._band)
        if cost:
            floor = max(floor, cost)  # nunca por debajo de tu costo
        return round(floor), round(price * (1 + self._band))

    def set_limits(self, item_id: str, floor: float | None, ceiling: float | None) -> None:
        if floor is not None and ceiling is not None and floor > ceiling:
            raise MonitorError("El mínimo no puede ser mayor que el máximo.")
        with self._sessions.begin() as session:
            item = self._get(session, item_id)
            item.price_floor, item.price_ceiling = floor, ceiling

    # --- revisar -------------------------------------------------------------
    def check_all(self) -> CheckReport:
        self.register_published()
        report = CheckReport()
        with self._sessions() as session:
            ids = list(session.scalars(select(MonitoredItem.item_id).where(MonitoredItem.active.is_(True))))
        for item_id in ids:
            try:
                self.check(item_id, report)
                report.checked += 1
            except MeliAPIError as exc:
                report.errors.append(f"{item_id}: Mercado Libre respondió {exc.status_code} ({exc.message or exc.error}).")
                log.warning("monitor_check_failed", extra={"item_id": item_id, "status": exc.status_code})
        return report

    def check(self, item_id: str, report: CheckReport | None = None) -> None:
        report = report or CheckReport()
        item = self._api.item(item_id)
        sale = self._api.sale_price(item_id) or {}
        reference = self._api.price_reference(item_id) or {}
        ptw = self._api.price_to_win(item_id) or {}
        performance = self._api.performance(item_id) or {}
        competing = ptw.get("status") in ("competing", "winning", "sharing_first_place")
        snap = Snap(
            status=item.get("status", "unknown"), sub_status=list(item.get("sub_status") or []),
            price=sale.get("amount") or item.get("price"), regular_price=sale.get("regular_amount"),
            available_quantity=item.get("available_quantity"), sold_quantity=item.get("sold_quantity"),
            visits_30d=None, quality_score=performance.get("score"),
            reference_price=(reference.get("suggested_price") or {}).get("amount") or None,
            price_to_win=ptw.get("price_to_win") if competing else None,
            unanswered_questions=len(self._api.unanswered_questions(item_id)),
        )
        daily = self._api.visits_daily(item_id)
        snap.visits_30d = self._api.visits_last_days(item_id)  # el total oficial; la serie por día es para gráficos
        automation = self._api.automation_active(item_id)
        visits_total = self._api.visits_total(item_id)
        created = item.get("date_created")

        with self._sessions.begin() as session:
            monitored = self._get(session, item_id)
            previous = session.scalars(select(ItemSnapshot).where(ItemSnapshot.item_id == item_id)
                                       .order_by(ItemSnapshot.id.desc())).first()
            prev = Snap(previous.status, previous.sub_status, previous.price, previous.regular_price,
                        previous.available_quantity, previous.sold_quantity, previous.visits_30d, previous.quality_score,
                        previous.reference_price, previous.price_to_win, previous.unanswered_questions) if previous else None
            age = (utcnow() - as_utc(_parse(created))).days if created else 0
            alerts, proposal = evaluate(prev, snap, floor=monitored.price_floor, ceiling=monitored.price_ceiling,
                                        alert_pct=self._alert_pct, age_days=age, no_visits_days=self._no_visits_days)
            session.add(ItemSnapshot(
                item_id=item_id, status=snap.status, sub_status=snap.sub_status, price=snap.price,
                regular_price=snap.regular_price, available_quantity=snap.available_quantity,
                sold_quantity=snap.sold_quantity, visits_total=visits_total, visits_30d=snap.visits_30d,
                quality_score=snap.quality_score, quality_level=performance.get("level_wording"),
                reference_price=snap.reference_price, reference_status=reference.get("status"),
                price_to_win=snap.price_to_win, automation=automation, unanswered_questions=snap.unanswered_questions,
            ))
            for a in alerts:
                session.add(MonitorAlert(item_id=item_id, kind=a.kind, severity=a.severity, message=a.message, data=a.data))
                report.alerts.append(f"{monitored.title}: {a.message}")
            # El precio de Mercado Libre manda: si lo cambiaste allá, la app se actualiza
            own_price = snap.regular_price or snap.price  # sin la promoción: tu precio de lista
            if monitored.listing_id and own_price:
                listing = session.get(Listing, monitored.listing_id)
                if listing is not None and listing.price != own_price:
                    listing.price = own_price
            outside = own_price and ((monitored.price_floor and own_price < monitored.price_floor)
                                     or (monitored.price_ceiling and own_price > monitored.price_ceiling))
            if outside:
                # Lo cambiaste fuera de la app: los límites se corren a tu precio nuevo, así ninguna propuesta
                # te lo vuelve a llevar al rango viejo
                cost = None
                if monitored.listing_id and (listing := session.get(Listing, monitored.listing_id)) is not None:
                    cost = (session.get(Product, listing.product_id).seller_notes or {}).get("cost")
                old = (monitored.price_floor, monitored.price_ceiling)
                monitored.price_floor, monitored.price_ceiling = self._default_limits(own_price, cost)
                session.add(MonitorAlert(item_id=item_id, kind="limites", severity="info", data={"antes": old, "precio": own_price},
                                         message=(f"El precio cambió a {ars(own_price)} fuera de tus límites: se ajustaron a "
                                                  f"{ars(monitored.price_floor)} – {ars(monitored.price_ceiling)}.")))
                report.alerts.append(f"{monitored.title}: límites ajustados al precio nuevo ({ars(own_price)}).")
                proposal = None  # calculada con los límites viejos
            if previous is None and monitored.quality_estimate is not None and snap.quality_score is not None:
                # Calibración de la estimación de la Fase 5 con el puntaje real de Mercado Libre
                session.add(MonitorAlert(item_id=item_id, kind="calidad", severity="info", data={
                    "estimada": monitored.quality_estimate, "real": snap.quality_score},
                    message=f"Calidad real {snap.quality_score} (estimada antes de publicar: {monitored.quality_estimate})."))
            if snap.status == "closed":
                monitored.active = False
            monitored.last_checked_at = utcnow()
            if daily:
                merged = {**(monitored.visits_daily or {}), **daily}
                monitored.visits_daily = {d: merged[d] for d in sorted(merged)[-120:]}
            if monitored.listing_id:
                listing = session.get(Listing, monitored.listing_id)
                listing.item_status = snap.status
            # Una propuesta pendiente vence si el precio cambió o llega una más nueva
            pending = list(session.scalars(select(PriceProposal).where(
                PriceProposal.item_id == item_id, PriceProposal.status == ProposalStatus.PENDING)))
            for old in pending:
                if old.current_price != snap.price or (proposal and old.proposed_price != proposal.proposed):
                    old.status = ProposalStatus.EXPIRED
            new = None
            if proposal and snap.price and not any(p.status == ProposalStatus.PENDING and p.proposed_price == proposal.proposed
                                                   for p in pending):
                new = PriceProposal(item_id=item_id, current_price=snap.price, proposed_price=proposal.proposed,
                                    reason=proposal.reason, source=proposal.source, within_limits=proposal.within_limits)
                session.add(new)
                session.flush()
                report.proposals.append(f"{monitored.title}: {ars(snap.price)} → {ars(proposal.proposed)}")
            new_id = new.id if new else None
            auto_ok = (new is not None and self._auto and proposal.within_limits and not automation
                       and snap.regular_price is None
                       and abs(proposal.proposed - snap.price) / snap.price <= self._max_auto)
        if auto_ok:
            try:
                self.apply(new_id, origin="automatico")
                report.applied.append(f"{item_id}: {ars(proposal.proposed)} (automático, dentro de tus límites)")
            except MonitorError as exc:
                report.errors.append(str(exc))

    # --- acciones (con aprobación) -------------------------------------------
    def apply(self, proposal_id: int, origin: str = "terminal") -> float:
        with self._sessions() as session:
            proposal = session.get(PriceProposal, proposal_id)
            if proposal is None or proposal.status != ProposalStatus.PENDING:
                raise MonitorError("La propuesta ya no está pendiente.")
            item_id, expected, price = proposal.item_id, proposal.current_price, proposal.proposed_price
            within = proposal.within_limits
        if origin == "automatico" and not within:
            raise MonitorError("Fuera de tus límites: solo se aplica con tu aprobación.")
        if self._api.automation_active(item_id):
            self._close(proposal_id, ProposalStatus.ERROR, origin, "La publicación tiene automatización de precios de "
                        "Mercado Libre: el precio lo maneja la automatización.")
            raise MonitorError("Tiene automatización de precios activa en Mercado Libre: desactivala para cambiar el precio a mano.")
        current = (self._api.sale_price(item_id) or {}).get("amount")
        if current is not None and current != expected:
            self._close(proposal_id, ProposalStatus.EXPIRED, origin, f"El precio cambió a {ars(current)} desde la propuesta.")
            raise MonitorError(f"El precio ya cambió a {ars(current)}: la propuesta venció (no se pisó tu cambio).")
        try:
            self._api.update_price(item_id, price)
        except MeliAPIError as exc:
            self._close(proposal_id, ProposalStatus.ERROR, origin, f"{exc.status_code}: {exc.message or exc.error}")
            raise MonitorError(f"Mercado Libre no aceptó el precio ({exc.status_code}): {exc.message or exc.error}") from exc
        with self._sessions.begin() as session:
            proposal = session.get(PriceProposal, proposal_id)
            proposal.status, proposal.decided_by, proposal.decided_at = ProposalStatus.APPLIED, origin, utcnow()
            monitored = session.get(MonitoredItem, item_id)
            if monitored.listing_id:
                listing = session.get(Listing, monitored.listing_id)
                listing.price = price
                session.add(PriceHistory(listing_id=listing.id, product_id=listing.product_id, item_id=item_id,
                                         price=price, reason=f"Monitor: {proposal.reason} ({origin})"))
            session.add(MonitorAlert(item_id=item_id, kind="precio", severity="info",
                                     message=f"Precio cambiado de {ars(expected)} a {ars(price)} ({origin})."))
        log.info("monitor_price_applied", extra={"item_id": item_id, "origin": origin})
        if origin != "automatico":  # la revisión automática ya está en curso
            self._refresh(item_id)
        return price

    def _refresh(self, item_id: str) -> None:
        """Revisión inmediata (gratis) para que el panel y el dashboard muestren el cambio enseguida."""
        try:
            self.check(item_id)
        except MeliAPIError as exc:
            log.info("monitor_refresh_failed", extra={"item_id": item_id, "status": exc.status_code})

    def reject(self, proposal_id: int, origin: str = "terminal") -> None:
        self._close(proposal_id, ProposalStatus.REJECTED, origin)

    def add_stock(self, item_id: str, quantity: int) -> int:
        if quantity < 1:
            raise MonitorError("La cantidad tiene que ser 1 o más.")
        if self._api.multi_origin():
            raise MonitorError("Tu cuenta usa stock multiorigen: el stock se gestiona por depósito en Mercado Libre.")
        current = self._api.item(item_id).get("available_quantity") or 0
        total = current + quantity
        try:
            self._api.update_stock(item_id, total)
        except MeliAPIError as exc:
            raise MonitorError(f"Mercado Libre no aceptó el stock ({exc.status_code}): {exc.message or exc.error}") from exc
        with self._sessions.begin() as session:
            session.add(MonitorAlert(item_id=item_id, kind="stock", severity="info",
                                     message=f"Stock: {current} → {total} (sumaste {quantity})."))
        self._refresh(item_id)
        return total

    def questions(self, item_id: str) -> list[dict]:
        return self._api.unanswered_questions(item_id)

    def answer(self, question_id: int, text: str) -> None:
        text = text.strip()
        if not text:
            raise MonitorError("La respuesta está vacía.")
        if len(text) > 2000:
            raise MonitorError("La respuesta es demasiado larga (máximo 2000 caracteres).")
        try:
            self._api.answer(question_id, text)
        except MeliAPIError as exc:
            raise MonitorError(f"Mercado Libre no aceptó la respuesta ({exc.status_code}): {exc.message or exc.error}") from exc

    def mark_seen(self, item_id: str | None = None) -> None:
        with self._sessions.begin() as session:
            query = select(MonitorAlert).where(MonitorAlert.seen.is_(False))
            if item_id:
                query = query.where(MonitorAlert.item_id == item_id)
            for alert in session.scalars(query):
                alert.seen = True

    # --- internos --------------------------------------------------------------
    def _close(self, proposal_id: int, status: str, origin: str, error: str | None = None) -> None:
        with self._sessions.begin() as session:
            proposal = session.get(PriceProposal, proposal_id)
            proposal.status, proposal.decided_by, proposal.decided_at, proposal.error = status, origin, utcnow(), error

    @staticmethod
    def _get(session: Session, item_id: str) -> MonitoredItem:
        item = session.get(MonitoredItem, item_id)
        if item is None:
            raise MonitorError(f"{item_id} no está en el monitoreo.")
        return item


def _parse(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def due(last_checked, interval_minutes: int) -> bool:
    return last_checked is None or utcnow() - as_utc(last_checked) >= timedelta(minutes=interval_minutes)
