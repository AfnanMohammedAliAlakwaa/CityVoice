(() => {
  const root = document.documentElement;
  const appearance = document.getElementById("appearance");
  const themeButton = document.getElementById("theme-toggle");
  const preferredColor = window.matchMedia("(prefers-color-scheme: dark)");
  let transitionTimer;

  function isDark() {
    const mode = root.dataset.appearance || "auto";
    return mode === "dark" || (mode === "auto" && preferredColor.matches);
  }

  function updateThemeButton() {
    if (!themeButton) return;
    const dark = isDark();
    themeButton.dataset.mode = dark ? "dark" : "light";
    const label = dark ? "تفعيل الوضع الفاتح" : "تفعيل الوضع الداكن";
    themeButton.setAttribute("aria-label", label);
    themeButton.title = label;
  }

  if (appearance && themeButton) {
    themeButton.addEventListener("click", () => {
      clearTimeout(transitionTimer);
      root.classList.add("cv-theme-changing");
      appearance.value = isDark() ? "light" : "dark";
      appearance.dispatchEvent(new Event("change", { bubbles: true }));
      transitionTimer = setTimeout(() => root.classList.remove("cv-theme-changing"), 550);
    });
    appearance.addEventListener("change", updateThemeButton);
    preferredColor.addEventListener("change", updateThemeButton);
    updateThemeButton();
    requestAnimationFrame(() => themeButton.classList.add("cv-theme-ready"));
  }

  const avatarButton = document.getElementById("profile-avatar-button");
  const avatarForm = document.getElementById("profile-avatar-form");
  const avatarInput = document.getElementById("profile-avatar-file");
  const avatarImage = document.getElementById("profile-avatar-image");
  const avatarInitial = document.getElementById("profile-avatar-initial");
  const feedback = document.getElementById("header-feedback");
  let feedbackTimer;

  function notify(message, error = false) {
    if (!feedback) return;
    clearTimeout(feedbackTimer);
    feedback.textContent = message;
    feedback.dataset.error = String(error);
    feedback.hidden = false;
    if (!error) feedbackTimer = setTimeout(() => { feedback.hidden = true; }, 3500);
  }

  if (!avatarButton || !avatarForm || !avatarInput || !avatarImage || !avatarInitial) return;

  avatarButton.addEventListener("click", () => avatarInput.click());

  avatarInput.addEventListener("change", async () => {
    const file = avatarInput.files[0];
    if (!file) return;
    if (file.size > 5 * 1024 * 1024) {
      notify("حجم الصورة يجب ألا يتجاوز 5 ميجابايت.", true);
      avatarInput.value = "";
      return;
    }
    if (file.type && !["image/jpeg", "image/png", "image/webp"].includes(file.type)) {
      notify("اختر صورة بصيغة JPG أو PNG أو WEBP.", true);
      avatarInput.value = "";
      return;
    }

    const previousSrc = avatarImage.getAttribute("src");
    const previousHidden = avatarImage.hidden;
    const previousInitialHidden = avatarInitial.hidden;
    const preview = URL.createObjectURL(file);
    avatarImage.src = preview;
    avatarImage.hidden = false;
    avatarInitial.hidden = true;
    avatarButton.disabled = true;
    avatarButton.setAttribute("aria-busy", "true");
    avatarButton.classList.add("is-uploading");

    try {
      const response = await fetch(avatarForm.action, {
        method: "POST",
        body: new FormData(avatarForm),
        credentials: "same-origin",
        headers: { "Accept": "application/json" },
      });
      if (response.redirected || !(response.headers.get("content-type") || "").includes("application/json")) {
        throw new Error("حدّث الصفحة وتأكد من تسجيل الدخول ثم أعد المحاولة.");
      }
      const data = await response.json();
      if (!response.ok || !data.ok || typeof data.avatar_url !== "string") {
        const error = Object.values(data.errors || {}).flat()[0];
        throw new Error(error || data.error || "تعذر حفظ الصورة.");
      }
      avatarImage.src = data.avatar_url;
      notify("تم تحديث الصورة الشخصية.");
    } catch (error) {
      if (previousSrc) avatarImage.src = previousSrc;
      else avatarImage.removeAttribute("src");
      avatarImage.hidden = previousHidden;
      avatarInitial.hidden = previousInitialHidden;
      notify(error.message || "تعذر إكمال طلب الصورة. أعد المحاولة.", true);
    } finally {
      URL.revokeObjectURL(preview);
      avatarInput.value = "";
      avatarButton.disabled = false;
      avatarButton.removeAttribute("aria-busy");
      avatarButton.classList.remove("is-uploading");
    }
  });
})();
