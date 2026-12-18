(function () {
    'use strict';

    var scrollKey = 'sicatatin.navigation.scroll';
    var pageScriptClass = 'sicatatin-page-script';
    var navigationInProgress = false;
    var navigationCleared = false;

    if ('scrollRestoration' in window.history) {
        window.history.scrollRestoration = 'manual';
    }

    var resetNavigation = document.body.dataset.resetNavigation === 'true';
    if (resetNavigation) {
        try {
            window.sessionStorage.removeItem(scrollKey);
        } catch (error) {
            // Storage may be unavailable in restricted browsing modes.
        }
        window.requestAnimationFrame(function () {
            window.scrollTo({ top: 0, left: 0, behavior: 'auto' });
            document.body.dataset.resetNavigation = 'false';
            synchronizeActiveSidebar();
        });
    }

    function readStoredPosition(key) {
        try {
            var value = window.sessionStorage.getItem(key);
            if (value === null) return null;
            var position = Number(value);
            return Number.isFinite(position) ? position : null;
        } catch (error) {
            return null;
        }
    }

    function savePosition() {
        if (navigationCleared) return;
        try {
            window.sessionStorage.setItem(scrollKey, String(window.scrollY || window.pageYOffset || 0));
        } catch (error) {
            // Session storage is optional; navigation remains usable if it is blocked.
        }
    }

    function restorePosition() {
        var position = readStoredPosition(scrollKey);
        if (position !== null) {
            window.requestAnimationFrame(function () {
                window.scrollTo({ top: position, left: 0, behavior: 'auto' });
            });
        }
        synchronizeActiveSidebar();
    }

    function normalizePath(pathname) {
        return pathname.replace(/\/+$/, '') || '/';
    }

    function synchronizeActiveSidebar() {
        var currentPath = normalizePath(window.location.pathname);
        var links = Array.from(document.querySelectorAll('.app-sidebar .sidebar-link[href]'));
        var routeLink = links.find(function (link) {
            var linkUrl = new URL(link.href, window.location.href);
            return linkUrl.origin === window.location.origin
                && normalizePath(linkUrl.pathname) === currentPath;
        });
        var activeLink = routeLink || document.querySelector('.app-sidebar .sidebar-link.active');

        if (routeLink) {
            links.forEach(function (link) {
                link.classList.toggle('active', link === routeLink);
            });
        }

        if (activeLink) {
            window.requestAnimationFrame(function () {
                var sidebar = activeLink.closest('.sidebar-scroll');
                if (!sidebar) return;
                var sidebarRect = sidebar.getBoundingClientRect();
                var activeRect = activeLink.getBoundingClientRect();
                if (activeRect.top < sidebarRect.top) {
                    sidebar.scrollTop -= sidebarRect.top - activeRect.top;
                } else if (activeRect.bottom > sidebarRect.bottom) {
                    sidebar.scrollTop += activeRect.bottom - sidebarRect.bottom;
                }
            });
        }
    }

    function executePageScripts(incoming) {
        document.querySelectorAll('.' + pageScriptClass).forEach(function (script) {
            script.remove();
        });

        var existingInlineScripts = new Set(
            Array.from(document.querySelectorAll('script:not([src])')).map(function (script) {
                return script.textContent.trim();
            })
        );

        Array.from(incoming.querySelectorAll('script')).forEach(function (incomingScript) {
            var source = incomingScript.getAttribute('src');
            var inlineSource = incomingScript.textContent.trim();
            if (source) {
                var alreadyLoaded = Array.from(document.querySelectorAll('script[src]')).some(function (script) {
                    return script.getAttribute('src') === source;
                });
                if (alreadyLoaded) return;
                var externalScript = document.createElement('script');
                externalScript.src = source;
                externalScript.className = pageScriptClass;
                document.body.appendChild(externalScript);
                return;
            }
            if (!inlineSource || existingInlineScripts.has(inlineSource)) return;
            var pageScript = document.createElement('script');
            pageScript.className = pageScriptClass;
            pageScript.textContent = inlineSource;
            document.body.appendChild(pageScript);
        });
    }

    function renderPageHtml(html, url, pushState) {
        var incoming = new DOMParser().parseFromString(html, 'text/html');
        var incomingContent = incoming.querySelector('.app-content');
        var incomingNav = incoming.querySelector('.sidebar-nav');
        var incomingTopbar = incoming.querySelector('.topbar-heading');
        var currentContent = document.querySelector('.app-content');

        if (!incomingContent || !currentContent) return false;

        if (incomingTopbar) {
            var currentTopbar = document.querySelector('.topbar-heading');
            if (currentTopbar) currentTopbar.replaceWith(incomingTopbar);
        }
        if (incomingNav) {
            var currentNav = document.querySelector('.sidebar-nav');
            if (currentNav) currentNav.replaceWith(incomingNav);
        }

        currentContent.replaceWith(incomingContent);
        if (incoming.title) document.title = incoming.title;

        executePageScripts(incoming);
        bindNavigation();

        if (url && pushState) {
            window.history.pushState({ sicatatinNavigation: true }, '', url);
        }
        synchronizeActiveSidebar();
        restorePosition();
        return true;
    }

    window.sicatatinRenderPageHtml = renderPageHtml;

    function navigateInPlace(url, isHistoryNavigation) {
        if (navigationInProgress) return;
        navigationInProgress = true;
        document.documentElement.setAttribute('aria-busy', 'true');

        window.fetch(url, {
            credentials: 'same-origin',
            headers: { 'X-Requested-With': 'XMLHttpRequest' }
        }).then(function (response) {
            if (!response.ok) throw new Error('Halaman tidak dapat dimuat.');
            return response.text();
        }).then(function (html) {
            var rendered = renderPageHtml(html, url, !isHistoryNavigation);
            if (!rendered) {
                throw new Error('Struktur halaman tujuan tidak kompatibel.');
            }
        }).catch(function () {
            window.location.assign(url);
        }).finally(function () {
            navigationInProgress = false;
            document.documentElement.removeAttribute('aria-busy');
        });
    }

    function bindNavigation() {
        document.querySelectorAll('.app-sidebar a[href]').forEach(function (link) {
            if (link.dataset.sicatatinNavigationBound === 'true') return;
            link.dataset.sicatatinNavigationBound = 'true';
            if (link.classList.contains('sidebar-logout')) {
                link.addEventListener('click', function () {
                    navigationCleared = true;
                    try {
                        window.sessionStorage.removeItem(scrollKey);
                    } catch (error) {
                        // Logout still proceeds if storage is unavailable.
                    }
                });
                return;
            }
            link.addEventListener('click', function (event) {
                var href = link.getAttribute('href');
                if (!href || href.startsWith('#')) return;
                if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
                var targetUrl = new URL(href, window.location.href);
                if (targetUrl.origin !== window.location.origin) return;
                savePosition();
                event.preventDefault();
                navigateInPlace(targetUrl.href, false);
            });
        });
    }

    bindNavigation();

    window.addEventListener('pagehide', savePosition);
    window.addEventListener('popstate', function (event) {
        if (event.state && event.state.sicatatinNavigation) {
            navigateInPlace(window.location.href, true);
        } else {
            restorePosition();
        }
    });
    window.addEventListener('pageshow', restorePosition);
    window.addEventListener('pageshow', synchronizeActiveSidebar);

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', restorePosition);
        document.addEventListener('DOMContentLoaded', synchronizeActiveSidebar);
    } else {
        restorePosition();
        synchronizeActiveSidebar();
    }

    window.addEventListener('beforeunload', savePosition);
})();
