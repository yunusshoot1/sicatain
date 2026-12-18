(() => {
  const banner = document.getElementById('pwaInstallBanner');
  if (!banner) return;

  const installButton = document.getElementById('pwaInstallButton');
  const closeButton = document.getElementById('pwaInstallClose');
  const backdrop = document.getElementById('pwaInstallBackdrop');
  const iosHelp = document.getElementById('pwaIosHelp');
  const message = document.getElementById('pwaInstallMessage');
  const dismissedKey = 'sicatatin-pwa-install-dismissed';
  const isStandalone = window.matchMedia('(display-mode: standalone)').matches
    || window.navigator.standalone === true
    || document.referrer.startsWith('android-app://');
  const isIos = /iphone|ipad|ipod/i.test(window.navigator.userAgent)
    || (window.navigator.platform === 'MacIntel' && window.navigator.maxTouchPoints > 1);
  let installPrompt = null;
  let previousFocus = null;
  let previousBodyOverflow = '';

  if (isStandalone) return;

  const showBanner = () => {
    if (sessionStorage.getItem(dismissedKey) === '1') return;
    previousFocus = document.activeElement;
    previousBodyOverflow = document.body.style.overflow;
    banner.hidden = false;
    document.body.style.overflow = 'hidden';
    installButton.focus({ preventScroll: true });
  };
  const hideBanner = (rememberDismissal = false) => {
    if (banner.hidden) return;
    banner.hidden = true;
    document.body.style.overflow = previousBodyOverflow;
    if (rememberDismissal) sessionStorage.setItem(dismissedKey, '1');
    if (previousFocus instanceof HTMLElement && previousFocus.isConnected) {
      previousFocus.focus({ preventScroll: true });
    }
    previousFocus = null;
  };
  const dismissBanner = () => hideBanner(true);

  closeButton.addEventListener('click', dismissBanner);
  banner.addEventListener('click', (event) => {
    if (event.target === banner || event.target === backdrop) dismissBanner();
  });
  banner.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') {
      event.preventDefault();
      dismissBanner();
      return;
    }

    if (event.key === 'Tab' && event.shiftKey && document.activeElement === closeButton) {
      event.preventDefault();
      installButton.focus();
    } else if (event.key === 'Tab' && !event.shiftKey && document.activeElement === installButton) {
      event.preventDefault();
      closeButton.focus();
    }
  });

  window.addEventListener('beforeinstallprompt', (event) => {
    event.preventDefault();
    installPrompt = event;
    installButton.textContent = 'Instal Aplikasi';
    message.textContent = 'Akses kasir lebih cepat dari perangkat Anda.';
    iosHelp.hidden = true;
    showBanner();
  });

  window.addEventListener('appinstalled', () => {
    hideBanner();
    installPrompt = null;
  });

  installButton.addEventListener('click', async () => {
    if (!installPrompt) {
      if (isIos) {
        iosHelp.hidden = false;
        message.textContent = 'Ikuti langkah berikut untuk memasang aplikasi di iPhone atau iPad.';
      }
      return;
    }

    const prompt = installPrompt;
    installPrompt = null;
    await prompt.prompt();
    const choice = await prompt.userChoice;
    if (choice.outcome === 'accepted') dismissBanner();
  });

  if (isIos) {
    installButton.textContent = 'Cara memasang';
    message.textContent = 'Tambahkan aplikasi ke layar utama perangkat Anda.';
    showBanner();
  }

  if ('serviceWorker' in navigator) {
    navigator.serviceWorker.register('/service-worker.js').catch((error) => {
      console.error('PWA service worker registration failed:', error);
    });
  }
})();
