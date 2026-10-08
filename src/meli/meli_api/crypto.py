from cryptography.fernet import Fernet, InvalidToken

from meli.errors import ConfigError


class TokenCipher:
    """Cifra los tokens antes de guardarlos en la base."""

    def __init__(self, key: str):
        if not key:
            raise ConfigError("Falta TOKEN_ENCRYPTION_KEY. Generala con: meli keygen")
        try:
            self._fernet = Fernet(key.encode())
        except ValueError as exc:
            raise ConfigError("TOKEN_ENCRYPTION_KEY inválida. Generala con: meli keygen") from exc

    def encrypt(self, plaintext: str) -> bytes:
        return self._fernet.encrypt(plaintext.encode())

    def decrypt(self, ciphertext: bytes) -> str:
        try:
            return self._fernet.decrypt(ciphertext).decode()
        except InvalidToken as exc:
            raise ConfigError(
                "No se pudieron descifrar los tokens: ¿cambió TOKEN_ENCRYPTION_KEY? "
                "Volvé a correr `meli auth login`."
            ) from exc

    @staticmethod
    def generate_key() -> str:
        return Fernet.generate_key().decode()
