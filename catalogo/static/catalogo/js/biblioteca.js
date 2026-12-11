document.addEventListener("DOMContentLoaded", () => {
  const deleteForms = document.querySelectorAll(".form-eliminar-libro");
  deleteForms.forEach((form) => {
    form.addEventListener("submit", (event) => {
      const titulo = form.dataset.titulo || "este libro";
      const confirmado = window.confirm(`¿Seguro que deseas borrar "${titulo}"?`);
      if (!confirmado) {
        event.preventDefault();
      }
    });
  });

  const catCheckboxes = document.querySelectorAll('.cats-group input[type="checkbox"]');
  const syncChipState = (checkbox) => {
    const label = checkbox.closest("label");
    if (!label) return;
    if (checkbox.checked) {
      label.style.backgroundColor = "#8FB8D6";
      label.style.borderColor = "#3D5A80";
      label.style.color = "#232D3B";
      label.style.fontWeight = "600";
    } else {
      label.style.backgroundColor = "#FFFFFF";
      label.style.borderColor = "#8FB8D6";
      label.style.color = "#232D3B";
      label.style.fontWeight = "400";
    }
  };

  catCheckboxes.forEach((checkbox) => {
    syncChipState(checkbox);
    checkbox.addEventListener("change", () => syncChipState(checkbox));
  });

  const bindAdminCodeToggle = (selectId, groupId) => {
    const sel = document.getElementById(selectId);
    const grp = document.getElementById(groupId);
    if (!sel || !grp) return;
    const update = () => {
      grp.style.display = sel.value === "admin" ? "block" : "none";
    };
    update();
    sel.addEventListener("change", update);
  };

  bindAdminCodeToggle("login-tipo", "grupo-codigo-admin");

  const regTipo = document.getElementById("reg-tipo");
  const regCodigoGroup = document.getElementById("grupo-codigo-reg");
  const regMatriculaGroup = document.getElementById("grupo-matricula-reg");
  const syncRegistroCampos = () => {
    if (!regTipo) return;
    const esAdminSel = regTipo.value === "admin";
    if (regCodigoGroup) {
      regCodigoGroup.style.display = esAdminSel ? "block" : "none";
    }
    if (regMatriculaGroup) {
      regMatriculaGroup.style.display = esAdminSel ? "none" : "block";
    }
  };

  if (regTipo) {
    syncRegistroCampos();
    regTipo.addEventListener("change", syncRegistroCampos);
  }

  const toggleLibroBtn = document.getElementById("btn-toggle-form-libro");
  const panelLibroForm = document.getElementById("panel-form-libro");
  if (toggleLibroBtn && panelLibroForm) {
    toggleLibroBtn.addEventListener("click", () => {
      const estaVisible = window.getComputedStyle(panelLibroForm).display !== "none";
      panelLibroForm.style.display = estaVisible ? "none" : "block";
      toggleLibroBtn.setAttribute("aria-expanded", estaVisible ? "false" : "true");
      if (!toggleLibroBtn.textContent.includes("Ocultar edición")) {
        toggleLibroBtn.textContent = estaVisible ? "+ Registrar nuevo libro" : "Cerrar formulario";
      }
      if (!estaVisible) {
        const primerInput = panelLibroForm.querySelector('input[name="codigo"]');
        if (primerInput) primerInput.focus();
      }
    });
  }

  const btnAbrirPrestamo = document.getElementById("btn-abrir-prestamo-ficha");
  const panelPrestamoFicha = document.getElementById("panel-prestamo-en-ficha");
  if (btnAbrirPrestamo && panelPrestamoFicha) {
    btnAbrirPrestamo.addEventListener("click", () => {
      const visible = window.getComputedStyle(panelPrestamoFicha).display !== "none";
      panelPrestamoFicha.style.display = visible ? "none" : "block";
      btnAbrirPrestamo.setAttribute("aria-expanded", visible ? "false" : "true");
    });
  }

  const returnToggleButtons = document.querySelectorAll(".btn-toggle-devolucion");
  returnToggleButtons.forEach((btn) => {
    btn.addEventListener("click", () => {
      const targetId = btn.dataset.target;
      if (!targetId) return;
      const panel = document.getElementById(targetId);
      if (!panel) return;
      const visible = window.getComputedStyle(panel).display !== "none";
      panel.style.display = visible ? "none" : "block";
    });
  });

  const returnForms = document.querySelectorAll(".return-form");
  returnForms.forEach((form) => {
    form.addEventListener("submit", (event) => {
      const selectEstado = form.querySelector(".select-estado-devolucion");
      if (selectEstado && selectEstado.value === "Malo") {
        const ok = window.confirm(
          "Vas a devolver este libro en MAL estado. Se aplicará una penalización de 1 semana (7 días) sin poder pedir préstamos. ¿Confirmar?"
        );
        if (!ok) {
          event.preventDefault();
        }
      }
    });
  });

  const inputInicio = document.getElementById("prestamo-inicio");
  const inputDevolucion = document.getElementById("prestamo-devolucion");
  if (inputInicio && inputDevolucion) {
    const actualizarLimitesFecha = () => {
      if (!inputInicio.value) return;
      const base = new Date(`${inputInicio.value}T00:00:00`);
      const minDate = new Date(base);
      minDate.setDate(minDate.getDate() + 1);
      const maxDate = new Date(base);
      maxDate.setDate(maxDate.getDate() + 5);

      const toIso = (d) => d.toISOString().split("T")[0];
      inputDevolucion.min = toIso(minDate);
      inputDevolucion.max = toIso(maxDate);
      if (!inputDevolucion.value || inputDevolucion.value < inputDevolucion.min || inputDevolucion.value > inputDevolucion.max) {
        inputDevolucion.value = toIso(maxDate);
      }
    };
    actualizarLimitesFecha();
    inputInicio.addEventListener("change", actualizarLimitesFecha);
  }

  const inputBuscar = document.getElementById("input-buscar-catalogo");
  const gridLibros = document.getElementById("grid-tarjetas-libros");
  if (inputBuscar && gridLibros) {
    const tarjetas = Array.from(gridLibros.querySelectorAll("article.card"));
    const filtrarTarjetasEnVivo = () => {
      const termino = inputBuscar.value.trim().toLowerCase();
      tarjetas.forEach((card) => {
        const textoCard = card.textContent.toLowerCase();
        card.style.display = !termino || textoCard.includes(termino) ? "" : "none";
      });
    };
    inputBuscar.addEventListener("input", filtrarTarjetasEnVivo);
  }
});