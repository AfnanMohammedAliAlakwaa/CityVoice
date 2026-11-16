/* عناصر نموذج الدخول */

document.addEventListener("DOMContentLoaded", () => {
  const body = document.body;
  const card = document.getElementById("loginCard");
  const power = document.getElementById("lampPower");

  const eye = document.getElementById("eyeToggle");
  const password = document.getElementById("passField");

  const form = document.getElementById("authForm");
  const submit = document.getElementById("submitBtn");

  function openForm() {
    if (window.cityvoiceLamp) {
      window.cityvoiceLamp.open();
    } else {
      body.dataset.on = "true";
      card.inert = false;

      power.setAttribute("aria-expanded", "true");
    }
  }

  power.addEventListener("click", () => {
    if (window.cityvoiceLamp) {
      window.cityvoiceLamp.toggle();
    } else {
      openForm();
    }
  });

  document
    .getElementById("skipLogin")
    .addEventListener("click", openForm);

  /* إظهار كلمة المرور وإخفاؤها */

  eye.addEventListener("click", () => {
    const show = password.type === "password";

    password.type = show ? "text" : "password";

    eye.setAttribute("aria-pressed", String(show));

    eye.setAttribute(
      "aria-label",
      show ? "إخفاء كلمة المرور" : "إظهار كلمة المرور"
    );

    eye
      .querySelector(".eye-show")
      .classList.toggle("hidden", show);

    eye
      .querySelector(".eye-hide")
      .classList.toggle("hidden", !show);
  });

  /* إرسال النموذج إلى Django للتحقق من الحساب */

  form.addEventListener("submit", (event) => {
    if (form.dataset.preview === "true") {
      event.preventDefault();

      const notice = document.getElementById("previewNotice");

      if (notice) {
        notice.hidden = false;
      }

      return;
    }

    if (submit.disabled) {
      event.preventDefault();
      return;
    }

    submit.disabled = true;
    submit.setAttribute("aria-busy", "true");

    submit.querySelector(".btn-text").textContent =
      "جارٍ التحقق…";
  });

  /* إعادة الزر عند العودة إلى الصفحة */

  window.addEventListener("pageshow", () => {
    submit.disabled = false;
    submit.removeAttribute("aria-busy");

    submit.querySelector(".btn-text").textContent =
      "تسجيل الدخول";
  });
});


/* حركة المصباح */

document.addEventListener("DOMContentLoaded", () => {
  const reducedMotion = window.matchMedia(
    "(prefers-reduced-motion: reduce)"
  ).matches;

  if (!window.gsap || !window.Draggable || reducedMotion) {
    return;
  }

  try {
    gsap.registerPlugin(Draggable);

    const body = document.body;

    const cordBead = document.getElementById("cordBead");
    const cordHit = document.getElementById("cordHit");
    const elasticCord = document.getElementById("elasticCord");
    const shadeAssembly = document.getElementById("shadeAssembly");

    const loginCard = document.getElementById("loginCard");
    const power = document.getElementById("lampPower");

    const soundToggle = document.getElementById("soundToggle");

    const soundOnIcon = soundToggle.querySelector(".sound-on");
    const soundOffIcon = soundToggle.querySelector(".sound-off");

    let isOn = false;
    let isSoundEnabled = false;
    let isSimulatingPull = false;

    /* إحداثيات الحبل داخل SVG */

    const ANCHOR_X = 245;
    const ANCHOR_Y = 212;

    const REST_X = 245;
    const REST_Y = 300;

    const MAX_STRETCH = 120;
    const TRIGGER_PULL = 32;

    gsap.set(cordBead, {
      x: REST_X,
      y: REST_Y
    });

    let twangAmp = 0;
    let twangStartTime = 0;

    function renderElasticString(curX, curY) {
      let twangOffset = 0;

      if (twangAmp > 0.05) {
        const elapsed = performance.now() - twangStartTime;

        twangOffset =
          Math.sin(elapsed * 0.05) * twangAmp;
      }

      const midX =
        (ANCHOR_X + curX) / 2 + twangOffset;

      const midY = (ANCHOR_Y + curY) / 2;

      const stretchRatio = Math.max(
        1,
        (curY - ANCHOR_Y) / (REST_Y - ANCHOR_Y)
      );

      const strokeWidth = Math.max(
        1.6,
        2.6 / Math.sqrt(stretchRatio)
      );

      elasticCord.setAttribute(
        "d",
        `M ${ANCHOR_X} ${ANCHOR_Y} Q ${midX} ${midY} ${curX} ${curY}`
      );

      elasticCord.setAttribute(
        "stroke-width",
        strokeWidth.toFixed(2)
      );
    }

    /* الأصوات */

    let audioCtx = null;

    function initAudio() {
      try {
        if (!audioCtx) {
          const AudioContextClass =
            window.AudioContext || window.webkitAudioContext;

          if (AudioContextClass) {
            audioCtx = new AudioContextClass();
          }
        }

        if (audioCtx && audioCtx.state === "suspended") {
          audioCtx.resume().catch(() => {});
        }
      } catch {
        audioCtx = null;
      }
    }

    function playElasticPluckSound(pullDist, turningOn) {
      if (!isSoundEnabled) {
        return;
      }

      try {
        initAudio();

        if (!audioCtx) {
          return;
        }

        const now = audioCtx.currentTime;

        const osc = audioCtx.createOscillator();
        const oscGain = audioCtx.createGain();

        osc.type = "triangle";

        const startFreq =
          480 + Math.min(260, pullDist * 3);

        osc.frequency.setValueAtTime(startFreq, now);

        osc.frequency.exponentialRampToValueAtTime(
          140,
          now + 0.12
        );

        oscGain.gain.setValueAtTime(0.4, now);

        oscGain.gain.exponentialRampToValueAtTime(
          0.001,
          now + 0.14
        );

        osc.connect(oscGain);
        oscGain.connect(audioCtx.destination);

        osc.start(now);
        osc.stop(now + 0.15);

        if (pullDist >= TRIGGER_PULL) {
          const snap = audioCtx.createOscillator();
          const snapGain = audioCtx.createGain();

          snap.type = "sine";

          snap.frequency.setValueAtTime(
            turningOn ? 1800 : 1500,
            now + 0.02
          );

          snap.frequency.exponentialRampToValueAtTime(
            320,
            now + 0.06
          );

          snapGain.gain.setValueAtTime(
            0.35,
            now + 0.02
          );

          snapGain.gain.exponentialRampToValueAtTime(
            0.001,
            now + 0.065
          );

          snap.connect(snapGain);
          snapGain.connect(audioCtx.destination);

          snap.start(now + 0.02);
          snap.stop(now + 0.07);

          if (turningOn) {
            const hum = audioCtx.createOscillator();
            const humGain = audioCtx.createGain();

            hum.type = "sine";

            hum.frequency.setValueAtTime(
              120,
              now + 0.05
            );

            humGain.gain.setValueAtTime(0.001, now);

            humGain.gain.linearRampToValueAtTime(
              0.06,
              now + 0.08
            );

            humGain.gain.exponentialRampToValueAtTime(
              0.001,
              now + 0.35
            );

            hum.connect(humGain);
            humGain.connect(audioCtx.destination);

            hum.start(now + 0.05);
            hum.stop(now + 0.38);
          }
        }
      } catch {
        /* تعطل الصوت لا يمنع عمل الصفحة. */
      }
    }

    soundToggle.addEventListener("click", () => {
      isSoundEnabled = !isSoundEnabled;

      soundOnIcon.classList.toggle(
        "hidden",
        !isSoundEnabled
      );

      soundOffIcon.classList.toggle(
        "hidden",
        isSoundEnabled
      );

      soundToggle.setAttribute(
        "aria-pressed",
        String(isSoundEnabled)
      );

      soundToggle.setAttribute(
        "aria-label",
        isSoundEnabled ? "كتم الصوت" : "تفعيل الصوت"
      );

      if (isSoundEnabled) {
        initAudio();
      }
    });

    function playColorSwitchSound() {
      if (!isSoundEnabled) {
        return;
      }

      try {
        initAudio();

        if (!audioCtx) {
          return;
        }

        const now = audioCtx.currentTime;

        const osc = audioCtx.createOscillator();
        const gain = audioCtx.createGain();

        osc.type = "sine";

        osc.frequency.setValueAtTime(880, now);

        osc.frequency.exponentialRampToValueAtTime(
          1320,
          now + 0.05
        );

        gain.gain.setValueAtTime(0.12, now);

        gain.gain.exponentialRampToValueAtTime(
          0.001,
          now + 0.06
        );

        osc.connect(gain);
        gain.connect(audioCtx.destination);

        osc.start(now);
        osc.stop(now + 0.07);
      } catch {
        /* الصوت اختياري. */
      }
    }

    /* ألوان الجزيئات */

    const particleThemes = {
      amber: {
        fill: "255, 205, 120",
        glow: "255, 185, 80"
      },
      cyan: {
        fill: "140, 245, 255",
        glow: "0, 240, 255"
      },
      rose: {
        fill: "255, 160, 200",
        glow: "255, 51, 133"
      },
      mint: {
        fill: "160, 255, 200",
        glow: "0, 230, 118"
      },
      moonlight: {
        fill: "220, 235, 255",
        glow: "200, 220, 255"
      }
    };

    let activeParticleTheme = particleThemes.amber;

    /* تغيير لون المصباح */

    const colorDots =
      document.querySelectorAll(".color-dot-btn");

    let currentColor = "amber";

    colorDots.forEach((btn) => {
      btn.addEventListener("click", () => {
        const selectedColor = btn.dataset.color;

        if (selectedColor === currentColor) {
          return;
        }

        colorDots.forEach((dot) => {
          dot.classList.remove("active");
        });

        btn.classList.add("active");

        currentColor = selectedColor;
        body.dataset.color = currentColor;

        activeParticleTheme =
          particleThemes[currentColor] || particleThemes.amber;

        playColorSwitchSound();

        if (isOn) {
          gsap.fromTo(
            ".svg-light-beam, .ambient-glow",
            {
              opacity: 0.65
            },
            {
              opacity: 1,
              duration: 0.45,
              ease: "power1.out",

              onComplete: () => {
                gsap.set(
                  [".svg-light-beam", ".ambient-glow"],
                  {
                    clearProps: "opacity,visibility"
                  }
                );
              }
            }
          );
        }
      });
    });

    /* سحب الحبل */

    Draggable.create(cordBead, {
      type: "x,y",

      bounds: {
        minY: REST_Y,
        maxY: REST_Y + MAX_STRETCH,
        minX: REST_X - 45,
        maxX: REST_X + 45
      },

      cursor: "grab",
      activeCursor: "grabbing",

      onPress() {
        if (isSoundEnabled) {
          initAudio();
        }

        twangAmp = 0;
      },

      onDrag() {
        renderElasticString(this.x, this.y);

        const pullDist = this.y - REST_Y;

        const shadeTilt =
          (pullDist / MAX_STRETCH) * 1.8;

        gsap.set(shadeAssembly, {
          rotation: shadeTilt,
          transformOrigin: "215px 175px"
        });
      },

      onRelease() {
        handleElasticRelease(this.x, this.y);
      }
    });

    function handleElasticRelease(curX, curY) {
      const pullDist = curY - REST_Y;

      if (pullDist >= TRIGGER_PULL) {
        setLampState(!isOn);
      }

      playElasticPluckSound(pullDist, isOn);

      gsap.to(cordBead, {
        x: REST_X,
        y: REST_Y,

        duration: 1.15,
        ease: "elastic.out(2.2, 0.16)",

        onUpdate: () => {
          const bx = gsap.getProperty(cordBead, "x");
          const by = gsap.getProperty(cordBead, "y");

          renderElasticString(bx, by);
        }
      });

      twangAmp =
        (curX - REST_X) * 0.4 + pullDist * 0.3;

      twangStartTime = performance.now();

      gsap.to(
        {
          val: twangAmp
        },
        {
          val: 0,
          duration: 0.9,
          ease: "power2.out",

          onUpdate: function () {
            twangAmp = this.targets()[0].val;
          }
        }
      );

      gsap.to(shadeAssembly, {
        rotation: 0,
        duration: 0.7,
        ease: "back.out(2.2)",
        transformOrigin: "215px 175px"
      });
    }

    cordHit.addEventListener("click", () => {
      performSimulatedPull();
    });

    function performSimulatedPull() {
      if (isSimulatingPull) {
        return;
      }

      isSimulatingPull = true;

      if (isSoundEnabled) {
        initAudio();
      }

      gsap.to(cordBead, {
        y: REST_Y + 50,
        duration: 0.22,
        ease: "power2.in",

        onUpdate: () => {
          const by = gsap.getProperty(cordBead, "y");

          renderElasticString(REST_X, by);
        },

        onComplete: () => {
          handleElasticRelease(
            REST_X,
            REST_Y + 50
          );

          setTimeout(() => {
            isSimulatingPull = false;
          }, 500);
        }
      });

      gsap.to(shadeAssembly, {
        rotation: 1.8,
        duration: 0.22,
        ease: "power2.in",
        transformOrigin: "230px 188px"
      });
    }

    /* إظهار نموذج الدخول وإخفاؤه */

    function setLampState(targetState) {
      isOn = targetState;

      body.dataset.on = isOn ? "true" : "false";
      loginCard.inert = !isOn;

      power.setAttribute(
        "aria-expanded",
        String(isOn)
      );

      power.textContent = isOn
        ? "إخفاء نموذج الدخول"
        : "إضاءة المصباح وتسجيل الدخول";

      gsap.killTweensOf([
        ".bulb-glow-core",
        ".bulb-filament",
        ".svg-light-beam",
        ".ambient-glow",
        ".shade-reflector-on",
        loginCard,
        "#loginCard *"
      ]);

      gsap.set(
        [
          ".svg-light-beam",
          ".ambient-glow",
          ".shade-reflector-on"
        ],
        {
          clearProps: "opacity,visibility"
        }
      );

      const filament =
        document.querySelector(".bulb-filament");

      const bulbGlow =
        document.querySelector(".bulb-glow-core");

      if (isOn) {
        gsap
          .timeline()
          .to(filament, {
            stroke: "#ffffff",
            duration: 0.05
          })
          .to(bulbGlow, {
            opacity: 0.95,
            duration: 0.1,
            ease: "power2.out"
          });

        gsap.fromTo(
          loginCard,
          {
            y: 24,
            scale: 0.96,
            opacity: 0
          },
          {
            y: 0,
            scale: 1,
            opacity: 1,
            duration: 0.5,
            ease: "power2.out"
          }
        );

        gsap.fromTo(
          [
            ".card-header",
            ".form-group",
            ".options-row",
            ".submit-btn",
            ".account-help"
          ].join(","),
          {
            y: 14,
            opacity: 0
          },
          {
            y: 0,
            opacity: 1,
            duration: 0.45,
            stagger: 0.04,
            ease: "power2.out",
            delay: 0.08
          }
        );
      } else {
        gsap.set(bulbGlow, {
          opacity: 0,
          clearProps: "opacity"
        });

        gsap.set(filament, {
          stroke: "#555555",
          filter: "none",
          clearProps: "all"
        });

        gsap.to(loginCard, {
          y: 16,
          opacity: 0,
          scale: 0.96,
          duration: 0.22,
          ease: "power2.in",

          onComplete: () => {
            gsap.set(loginCard, {
              clearProps: "all"
            });
          }
        });

        gsap.set(loginCard, {
          rotateX: 0,
          rotateY: 0
        });
      }
    }

    /* الجزيئات المضيئة */

    const canvas = document.getElementById("dustCanvas");
    const ctx = canvas.getContext("2d");

    let width;
    let height;

    const particles = [];
    const PARTICLE_COUNT = 60;

    function resizeCanvas() {
      width = canvas.width = window.innerWidth;
      height = canvas.height = window.innerHeight;
    }

    window.addEventListener("resize", resizeCanvas);

    resizeCanvas();

    class Particle {
      constructor() {
        this.reset();
      }

      reset() {
        this.x = Math.random() * width;
        this.y = Math.random() * height;

        this.radius = Math.random() * 2 + 0.6;

        this.vx = (Math.random() - 0.4) * 0.35;
        this.vy = -Math.random() * 0.4 - 0.15;

        this.alpha = Math.random() * 0.6 + 0.2;

        this.pulseSpeed = Math.random() * 0.03 + 0.01;
        this.pulse = Math.random() * Math.PI;
      }

      update() {
        this.x += this.vx;
        this.y += this.vy;
        this.pulse += this.pulseSpeed;

        if (this.y < 0) {
          this.y = height;
        }

        if (this.x < 0) {
          this.x = width;
        }

        if (this.x > width) {
          this.x = 0;
        }
      }

      draw() {
        const currentAlpha =
          (Math.sin(this.pulse) * 0.3 + 0.7) * this.alpha;

        const factor = isOn ? 1 : 0.08;

        ctx.save();
        ctx.beginPath();

        ctx.arc(
          this.x,
          this.y,
          this.radius,
          0,
          Math.PI * 2
        );

        ctx.fillStyle =
          `rgba(${activeParticleTheme.fill}, ${currentAlpha * factor})`;

        if (isOn) {
          ctx.shadowBlur = 7;

          ctx.shadowColor =
            `rgba(${activeParticleTheme.glow}, 0.5)`;
        }

        ctx.fill();
        ctx.restore();
      }
    }

    for (let i = 0; i < PARTICLE_COUNT; i++) {
      particles.push(new Particle());
    }

    function renderParticles() {
      if (!ctx) {
        return;
      }

      ctx.clearRect(0, 0, width, height);

      particles.forEach((particle) => {
        particle.update();
        particle.draw();
      });

      requestAnimationFrame(renderParticles);
    }

    renderParticles();

    /* ميل خفيف للنموذج مع حركة الماوس */

    const formStage =
      document.querySelector(".form-stage");

    formStage.addEventListener("mousemove", (event) => {
      const finePointer = window.matchMedia(
        "(pointer: fine)"
      ).matches;

      if (!isOn || !finePointer) {
        return;
      }

      const rect = formStage.getBoundingClientRect();

      const x =
        event.clientX - rect.left - rect.width / 2;

      const y =
        event.clientY - rect.top - rect.height / 2;

      gsap.to(loginCard, {
        rotateX: -(y / rect.height) * 9,
        rotateY: (x / rect.width) * 9,
        duration: 0.5,
        ease: "power1.out",
        transformPerspective: 900
      });
    });

    formStage.addEventListener("mouseleave", () => {
      gsap.to(loginCard, {
        rotateX: 0,
        rotateY: 0,
        duration: 0.7,
        ease: "power2.out"
      });
    });

    /* الحالة الأولى للصفحة */

    renderElasticString(REST_X, REST_Y);

    window.cityvoiceLamp = {
      open: () => setLampState(true),
      toggle: performSimulatedPull
    };

    setLampState(
      body.dataset.errors === "true" ||
      body.dataset.bound === "true"
    );
  } catch {
    /* إبقاء الدخول متاحًا إذا تعطل تأثير المصباح. */

    document.body.dataset.on = "true";

    const card = document.getElementById("loginCard");
    const power = document.getElementById("lampPower");

    card.inert = false;
    card.removeAttribute("style");

    power.setAttribute("aria-expanded", "true");

    console.warn(
      "Lamp effect unavailable; login remains available."
    );
  }
});