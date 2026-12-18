(() => {
  if (window.location.protocol === 'file:') return;

  const overlay = document.getElementById('loginLoadingOverlay');
  if (!overlay) return;

  document.querySelectorAll('#loginForm, .pwa-login-form').forEach((form) => {
    form.addEventListener('submit', (event) => {
      if (!form.reportValidity()) return;

      event.preventDefault();
      overlay.hidden = false;
      form.setAttribute('aria-busy', 'true');

      const submitButton = form.querySelector('button[type="submit"]');
      if (submitButton) submitButton.disabled = true;

      window.requestAnimationFrame(() => {
        window.setTimeout(() => HTMLFormElement.prototype.submit.call(form), 180);
      });
    });
  });
})();
