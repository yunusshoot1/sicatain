(() => {
    const passwordInputs = document.querySelectorAll('input[data-password-strength]');
    const forms = new Set();
    const minimumLength = 10;

    passwordInputs.forEach((input, index) => {
        input.minLength = minimumLength;
        if (!input.hasAttribute('maxlength')) input.maxLength = 255;

        const indicator = document.createElement('div');
        const message = document.createElement('div');
        const icon = document.createElement('i');
        const text = document.createElement('span');
        const track = document.createElement('div');
        const progress = document.createElement('div');
        const indicatorId = `password-strength-${index + 1}`;

        indicator.className = 'password-strength is-neutral';
        indicator.id = indicatorId;
        indicator.setAttribute('role', 'status');
        indicator.setAttribute('aria-live', 'polite');
        indicator.setAttribute('aria-atomic', 'true');
        message.className = 'password-strength-message';
        icon.className = 'password-strength-icon bi bi-info-circle-fill';
        icon.setAttribute('aria-hidden', 'true');
        track.className = 'password-strength-track';
        track.setAttribute('role', 'progressbar');
        track.setAttribute('aria-label', 'Panjang password');
        track.setAttribute('aria-valuemin', '0');
        track.setAttribute('aria-valuemax', String(minimumLength));
        progress.className = 'password-strength-progress';
        message.append(icon, text);
        track.append(progress);
        indicator.append(message, track);

        const inputGroup = input.closest('.input-group');
        (inputGroup || input).insertAdjacentElement('afterend', indicator);
        const describedBy = new Set(
            (input.getAttribute('aria-describedby') || '').split(/\s+/).filter(Boolean)
        );
        describedBy.add(indicatorId);
        input.setAttribute('aria-describedby', Array.from(describedBy).join(' '));

        const updateIndicator = () => {
            const length = Array.from(input.value).length;
            let state = 'neutral';
            let status = 'Minimal 10 karakter.';
            let iconClass = 'bi-info-circle-fill';

            if (length > 0 && length < 5) {
                state = 'short';
                status = `${length}/10 karakter — Password terlalu pendek.`;
                iconClass = 'bi-exclamation-triangle-fill';
            } else if (length < minimumLength && length >= 5) {
                state = 'progress';
                status = `${length}/10 karakter — Kurang ${minimumLength - length} karakter lagi.`;
                iconClass = 'bi-exclamation-triangle-fill';
            } else if (length >= minimumLength) {
                state = 'valid';
                status = `${length}/10 karakter — Password sudah memenuhi persyaratan.`;
                iconClass = 'bi-check-circle-fill';
            }

            indicator.className = `password-strength is-${state}`;
            icon.className = `password-strength-icon bi ${iconClass}`;
            text.textContent = status;
            progress.style.width = `${Math.min(length / minimumLength, 1) * 100}%`;
            track.setAttribute('aria-valuenow', String(Math.min(length, minimumLength)));

            const invalidLength = length > 0 && length < minimumLength;
            const requiredEmpty = input.required && length === 0;
            input.setCustomValidity(
                invalidLength
                    ? 'Password harus minimal 10 karakter.'
                    : requiredEmpty
                        ? 'Password wajib diisi.'
                        : ''
            );
        };

        input.addEventListener('input', updateIndicator);
        updateIndicator();
        if (input.form) forms.add(input.form);
    });

    forms.forEach(form => {
        form.addEventListener('submit', event => {
            const invalidInput = Array.from(
                form.querySelectorAll('input[data-password-strength]')
            ).find(input => {
                const length = Array.from(input.value).length;
                return (input.required && length === 0) || (length > 0 && length < minimumLength);
            });
            if (!invalidInput) return;
            event.preventDefault();
            event.stopImmediatePropagation();
            invalidInput.reportValidity();
        }, true);
    });
})();
