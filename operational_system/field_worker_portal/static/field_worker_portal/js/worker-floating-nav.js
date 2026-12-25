/* CityVoice worker navigation v4: immediate navigation with parallel animation. */
(() => {
    "use strict";
    const nav = document.querySelector(".fw-bottom-nav");
    if (!nav || nav.dataset.cvFloatingNav) return;
    const links = Array.from(nav.querySelectorAll("a[href]"))
        .filter(link => link.querySelector("svg"));
    if (links.length < 2) return;
    // Worker templates mark the current page with .active, unlike the citizen
    // portal. Nested detail pages fall back to the longest matching tab URL.
    let active = links.find(link => link.getAttribute("aria-current") === "page") ||
        links.find(link => link.classList.contains("active"));
    if (!active) {
        const matches = links.filter(link => {
            const url = new URL(link.href, location.href);
            const prefix = url.pathname.replace(/\/$/, "");
            return url.origin === location.origin &&
                (location.pathname === prefix || location.pathname.startsWith(prefix + "/"));
        });
        matches.sort((a, b) => new URL(b.href, location.href).pathname.length - new URL(a.href, location.href).pathname.length);
        active = matches[0] || links[0];
    }
    links.forEach(link => {
        if (link === active) link.setAttribute("aria-current", "page");
        else if (link.getAttribute("aria-current") === "page") link.removeAttribute("aria-current");
    });
    nav.dataset.cvFloatingNav = "worker-4";
    nav.classList.add("cv-nav--floating");
    nav.style.setProperty("--cv-nav-count", String(links.length));
    document.body.classList.add("fw-has-floating-nav");
    const motion = window.matchMedia("(prefers-reduced-motion: reduce)");
    const storageKey = "cityvoice:worker-nav:movement:v1";
    const orb = document.createElement("span");
    orb.className = "cv-nav-orb";
    orb.setAttribute("aria-hidden", "true");
    const ns = "http://www.w3.org/2000/svg";
    const skin = document.createElementNS(ns, "svg");
    skin.setAttribute("class", "cv-nav-skin");
    skin.setAttribute("aria-hidden", "true");
    skin.setAttribute("focusable", "false");
    const surface = document.createElementNS(ns, "path");
    surface.setAttribute("class", "cv-nav-skin-fill");
    skin.append(surface);
    nav.prepend(skin);
    nav.prepend(orb);

    links.forEach(link => {
        const svg = link.querySelector("svg");
        let shell = link.querySelector(".fw-nav-icon");
        if (!shell || !shell.contains(svg)) {
            shell = document.createElement("span");
            svg.before(shell);
            shell.append(svg);
        }
        shell.classList.add("cv-nav-icon-shell");
        // Keep existing text and child handlers; only group the label visually.
        const labelNodes = Array.from(link.childNodes).filter(node =>
            node !== shell && !(node.nodeType === 1 && node.contains(shell)));
        const label = document.createElement("span");
        label.className = "cv-nav-label";
        labelNodes.forEach(node => label.append(node));
        link.append(label);
    });

    const selected = () => links.find(link => link.getAttribute("aria-current") === "page");
    const linkPath = link => new URL(link.href, location.href).pathname;
    const position = link => {
        const rect = link.querySelector(".cv-nav-icon-shell").getBoundingClientRect();
        return rect.left + rect.width / 2 - nav.getBoundingClientRect().left;
    };
    let iconLink = null;
    const highlight = link => {
        links.forEach(item => item.classList.toggle("cv-nav-selected", item === link));
        if (link && iconLink !== link) {
            const icon = link.querySelector(".cv-nav-icon-shell svg") || link.querySelector("svg");
            if (icon) {
                const copy = icon.cloneNode(true);
                copy.setAttribute("aria-hidden", "true");
                copy.setAttribute("focusable", "false");
                orb.replaceChildren(copy);
                iconLink = link;
            }
        }
    };
    let center = null;
    let animationFrame = 0;
    let reflowFrame = 0;
    let motionPlan = null;
    const duration = 460;

    function draw(x, bend = 0) {
        const bounds = nav.getBoundingClientRect();
        if (bounds.width < 1 || bounds.height < 1) return;
        center = x;
        // Snap to physical pixels to avoid a fuzzy border at fractional widths.
        const ratio = window.devicePixelRatio || 1;
        const left = nav.classList.contains("cv-nav--moving") ? x - 22 : Math.round((x - 22) * ratio) / ratio;
        nav.style.setProperty("--cv-nav-x", `${left}px`);
        // Use the bead's snapped center for the socket as well, including on
        // fractional-pixel mobile widths. The notch cannot lag behind the bead.
        const cx = left + 22;
        const width = bounds.width;
        const height = bounds.height;
        const radius = 27;
        const minReach = Math.sqrt(radius * radius + 2 * radius);
        const corner = Math.max(0, Math.min(24, height / 3,
            cx - minReach - .5, width - cx - minReach - .5));
        const shoulder = (space, requested) => Math.max(1, Math.min(requested,
            (Math.pow(Math.max(radius, space - corner - .5), 2) - radius * radius) / (2 * radius)));
        const sL = shoulder(cx, 6 + 2 * Math.abs(bend) + bend);
        const sR = shoulder(width - cx, 6 + 2 * Math.abs(bend) - bend);
        const reachL = Math.sqrt(radius * radius + 2 * radius * sL);
        const reachR = Math.sqrt(radius * radius + 2 * radius * sR);
        const leftX = cx - reachL * radius / (radius + sL);
        const leftY = sL * radius / (radius + sL);
        const rightX = cx + reachR * radius / (radius + sR);
        const rightY = sR * radius / (radius + sR);
        skin.setAttribute("viewBox", `0 0 ${width} ${height}`);
        surface.setAttribute("d", [
            `M ${corner} 0 H ${cx - reachL}`,
            `A ${sL} ${sL} 0 0 1 ${leftX} ${leftY}`,
            `A ${radius} ${radius} 0 0 0 ${rightX} ${rightY}`,
            `A ${sR} ${sR} 0 0 1 ${cx + reachR} 0`,
            `H ${width - corner} Q ${width} 0 ${width} ${corner}`,
            `V ${height} H 0 V ${corner} Q 0 0 ${corner} 0 Z`
        ].join(" "));
    }

    function place(link, animate = false, continuation = null) {
        cancelAnimationFrame(animationFrame);
        if (!link) return;
        const target = position(link);
        const start = continuation ? continuation.from : center;
        const at = continuation ? continuation.at : Date.now();
        if (!animate || motion.matches || start === null || Math.abs(target - start) < .5 || Date.now() - at >= duration) {
            motionPlan = null;
            nav.classList.remove("cv-nav--moving");
            draw(target);
            return;
        }
        nav.classList.add("cv-nav--moving");
        const plan = {link, fromRatio: start / nav.getBoundingClientRect().width, at};
        motionPlan = plan;
        function step() {
            if (motionPlan !== plan) return;
            const from = plan.fromRatio * nav.getBoundingClientRect().width;
            const to = position(link);
            const direction = Math.sign(to - from);
            const progress = Math.min(1, Math.max(0, (Date.now() - plan.at) / duration));
            const eased = .5 - .5 * Math.cos(Math.PI * progress);
            draw(from + (to - from) * eased, direction * Math.sin(progress * Math.PI));
            if (progress < 1) animationFrame = requestAnimationFrame(step);
            else {
                motionPlan = null;
                nav.classList.remove("cv-nav--moving");
                draw(to);
            }
        }
        // Paint the elapsed phase immediately on the arriving document.
        step();
    }

    const current = selected();
    highlight(current);
    place(current);
    let pending = null;
    try {
        const stored = JSON.parse(sessionStorage.getItem(storageKey) || "null");
        sessionStorage.removeItem(storageKey);
        if (stored && stored.to === location.pathname && Date.now() - stored.at < 15000 && Date.now() >= stored.at) pending = stored;
    } catch (_) { /* Storage is optional. Normal links keep working. */ }
    const previous = pending && links.find(link => linkPath(link) === pending.from);
    if (pending && pending.mode === "parallel" && !pending.settled && !motion.matches) {
        const start = Number.isFinite(pending.startRatio) && pending.startRatio >= 0 && pending.startRatio <= 1 ?
            pending.startRatio * nav.getBoundingClientRect().width : previous ? position(previous) : null;
        if (start !== null) place(current, true, {from: start, at: pending.at});
        nav.classList.add("cv-nav--ready");
    } else if (previous && previous !== current && !pending.settled && !motion.matches) {
        highlight(previous);
        place(previous);
        nav.classList.add("cv-nav--ready");
        void orb.getBoundingClientRect();
        requestAnimationFrame(() => {
            highlight(current);
            place(current, true);
        });
    } else {
        nav.classList.add("cv-nav--ready");
    }

    let previewLink = null;
    function resetPreview() {
        previewLink = null;
        cancelAnimationFrame(animationFrame);
        nav.classList.remove("cv-nav--leaving");
        try { sessionStorage.removeItem(storageKey); } catch (_) { /* Optional storage. */ }
        highlight(selected());
        place(selected());
    }

    nav.addEventListener("click", event => {
        const link = event.target.closest("a[href]");
        if (!links.includes(link) || event.defaultPrevented || event.button !== 0 ||
            event.metaKey || event.ctrlKey || event.shiftKey || event.altKey ||
            link.hasAttribute("download") || (link.target && link.target !== "_self")) return;
        const destination = new URL(link.href, location.href);
        const active = selected();
        if (!active || destination.origin !== location.origin) return;
        if (destination.pathname === location.pathname) {
            if (previewLink) resetPreview();
            return;
        }
        const at = Date.now();
        const start = center === null ? position(active) : center;
        try {
            sessionStorage.setItem(storageKey, JSON.stringify({
                mode: "parallel", from: linkPath(active), to: destination.pathname,
                at, startRatio: start / nav.getBoundingClientRect().width, settled: motion.matches
            }));
        } catch (_) { /* Storage is optional; normal links remain immediate. */ }
        if (motion.matches) return;

        previewLink = link;
        nav.classList.add("cv-nav--leaving");
        try {
            highlight(link);
            place(link, true, {from: start, at});
        } catch (_) { /* Never block a link for a visual enhancement. */ }
        // No preventDefault, timer, fetch or location.assign: the browser starts
        // the real page request immediately and the next page resumes the bead.
    });

    document.addEventListener("click", event => {
        if (!previewLink || event.defaultPrevented || event.button !== 0 ||
            event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        const link = event.target.closest("a[href]");
        if (link && !nav.contains(link) && !link.hasAttribute("download") &&
            (!link.target || link.target === "_self")) resetPreview();
    }, true);
    document.addEventListener("submit", () => { if (previewLink) resetPreview(); }, true);
    document.addEventListener("keydown", event => {
        if (previewLink && event.key === "Escape") resetPreview();
    });

    function reflow() {
        cancelAnimationFrame(reflowFrame);
        cancelAnimationFrame(animationFrame);
        reflowFrame = requestAnimationFrame(() => {
            const plan = motionPlan;
            const link = previewLink || selected();
            highlight(link);
            if (plan && !motion.matches) place(plan.link, true, {
                from: plan.fromRatio * nav.getBoundingClientRect().width, at: plan.at
            });
            else place(link);
        });
    }
    if ("ResizeObserver" in window) {
        let previousSize = `${nav.getBoundingClientRect().width}:${nav.getBoundingClientRect().height}`;
        new ResizeObserver(() => {
            const rect = nav.getBoundingClientRect();
            const size = `${rect.width}:${rect.height}`;
            if (size !== previousSize) { previousSize = size; reflow(); }
        }).observe(nav);
    }
    window.addEventListener("resize", reflow, {passive: true});
    window.addEventListener("pagehide", () => {
        cancelAnimationFrame(animationFrame);
        cancelAnimationFrame(reflowFrame);
        motionPlan = null;
    });
    window.addEventListener("pageshow", event => {
        if (event.persisted) { resetPreview(); reflow(); }
    });
    motion.addEventListener?.("change", reflow);
    new MutationObserver(() => { highlight(selected()); place(selected(), true); })
        .observe(nav, {subtree: true, attributes: true, attributeFilter: ["aria-current"]});
})();
