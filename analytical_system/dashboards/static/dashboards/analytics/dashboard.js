(function () {
    "use strict";

    const menuToggle = document.getElementById("menuToggle");
    const scrim = document.getElementById("sidebarScrim");

    function closeSidebar() {
        document.body.classList.remove("sidebar-open");
    }

    if (menuToggle) {
        menuToggle.addEventListener("click", function () {
            document.body.classList.toggle("sidebar-open");
        });
    }
    if (scrim) scrim.addEventListener("click", closeSidebar);

    const canvas = document.getElementById("trendChart");
    if (!canvas) return;

    const readJson = function (id) {
        const node = document.getElementById(id);
        if (!node) return [];
        try { return JSON.parse(node.textContent || "[]"); }
        catch (_) { return []; }
    };

    const labels = readJson("trend-labels");
    const complaints = readJson("trend-complaints").map(Number);
    const completed = readJson("trend-completed").map(Number);

    function drawChart() {
        const rect = canvas.getBoundingClientRect();
        if (!rect.width || !rect.height) return;
        const ratio = Math.max(window.devicePixelRatio || 1, 1);
        canvas.width = Math.round(rect.width * ratio);
        canvas.height = Math.round(rect.height * ratio);
        const ctx = canvas.getContext("2d");
        ctx.setTransform(ratio, 0, 0, ratio, 0, 0);

        const width = rect.width;
        const height = rect.height;
        const pad = { top: 18, right: 14, bottom: 35, left: 34 };
        const plotW = width - pad.left - pad.right;
        const plotH = height - pad.top - pad.bottom;
        const values = complaints.concat(completed);
        const maxValue = Math.max(1, ...values);
        const step = maxValue <= 5 ? 1 : Math.ceil(maxValue / 4);
        const ceiling = Math.max(step * 4, step);

        ctx.clearRect(0, 0, width, height);
        ctx.font = "10px Segoe UI, Tahoma, Arial";
        ctx.textAlign = "right";
        ctx.textBaseline = "middle";
        for (let i = 0; i <= 4; i++) {
            const y = pad.top + (plotH * i / 4);
            const value = ceiling - (ceiling * i / 4);
            ctx.strokeStyle = "rgba(145,162,186,.13)";
            ctx.lineWidth = 1;
            ctx.beginPath(); ctx.moveTo(pad.left, y); ctx.lineTo(width - pad.right, y); ctx.stroke();
            ctx.fillStyle = "#71839d";
            ctx.fillText(String(Math.round(value)), pad.left - 8, y);
        }

        const xAt = (index) => labels.length <= 1
            ? pad.left + plotW / 2
            : pad.left + (plotW * index / (labels.length - 1));
        const yAt = (value) => pad.top + plotH - (Math.max(0, value) / ceiling) * plotH;

        function line(data, color) {
            if (!data.length) return;
            ctx.beginPath();
            data.forEach((value, index) => {
                const x = xAt(index), y = yAt(value);
                if (index === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
            });
            ctx.strokeStyle = color;
            ctx.lineWidth = 2.5;
            ctx.lineJoin = "round";
            ctx.lineCap = "round";
            ctx.stroke();
            data.forEach((value, index) => {
                const x = xAt(index), y = yAt(value);
                ctx.beginPath(); ctx.arc(x, y, 3, 0, Math.PI * 2);
                ctx.fillStyle = color; ctx.fill();
                ctx.strokeStyle = "#111c2d"; ctx.lineWidth = 1.5; ctx.stroke();
            });
        }

        line(complaints, "#55a6ff");
        line(completed, "#4fd1a1");

        const labelEvery = Math.max(1, Math.ceil(labels.length / 6));
        ctx.fillStyle = "#71839d";
        ctx.textAlign = "center";
        ctx.textBaseline = "top";
        labels.forEach((label, index) => {
            if (index % labelEvery !== 0 && index !== labels.length - 1) return;
            const shortLabel = String(label).slice(2);
            ctx.fillText(shortLabel, xAt(index), height - pad.bottom + 12);
        });
    }

    drawChart();
    let resizeTimer;
    window.addEventListener("resize", function () {
        window.clearTimeout(resizeTimer);
        resizeTimer = window.setTimeout(drawChart, 100);
    });
})();
