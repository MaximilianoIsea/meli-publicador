// Muestra cuántas fotos se eligieron (el botón nativo del navegador queda oculto y en otro idioma).
document.addEventListener("change", function (event) {
  var input = event.target;
  if (!input.matches || !input.matches('input[type="file"]')) return;
  var out = document.getElementById(input.id + "-n");
  if (!out) return;
  var n = input.files ? input.files.length : 0;
  out.textContent = n === 0 ? "Ninguna foto elegida" : n === 1 ? "1 foto elegida: " + input.files[0].name : n + " fotos elegidas";
});
