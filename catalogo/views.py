import re
import unicodedata
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlencode

from django.apps import apps
from django.conf import settings
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.db import IntegrityError, connection
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from .models import Categoria, CategoriaLibro, Ejemplar

PORTADAS_DIR = Path(settings.BASE_DIR) / "catalogo" / "static" / "catalogo" / "portadas"
CODIGO_ADMIN_SECRETO = getattr(settings, "CODIGO_ADMIN_SECRETO", "ADMIN-2026")
MAX_DIAS_PRESTAMO = 5
MAX_PRESTAMOS_POR_USUARIO = 3
DIAS_GRACIA_AUTO_DEVOLUCION = 7


def _url_catalogo(**params):
    base = reverse("lista_catalogo")
    limpios = {k: v for k, v in params.items() if v not in (None, "")}
    if not limpios:
        return base
    return f"{base}?{urlencode(limpios)}"


def _es_admin(user):
    return bool(user and user.is_authenticated and (user.is_superuser or user.is_staff))


def _normalizar_slug(texto):
    limpio = unicodedata.normalize("NFKD", texto or "").encode("ascii", "ignore").decode("ascii")
    limpio = re.sub(r"[^a-zA-Z0-9]+", "_", limpio.lower()).strip("_")
    return limpio


def _buscar_portada_static(ejemplar):
    if not PORTADAS_DIR.exists():
        return None

    archivos_por_stem = {}
    for archivo in PORTADAS_DIR.iterdir():
        if archivo.is_file() and archivo.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp"):
            archivos_por_stem[_normalizar_slug(archivo.stem)] = archivo.name

    candidatos = [
        _normalizar_slug(ejemplar.codigo),
        _normalizar_slug(ejemplar.titulo_libro),
    ]

    alias = {
        "cien_anos_de_soledad": "cien_anos",
        "el_principito": "principito",
        "don_quijote_de_la_mancha": "quijote",
        "orgullo_y_prejuicio": "orgullo_prejuicio",
        "la_odisea": "odisea",
    }
    for cand in list(candidatos):
        if cand in alias:
            candidatos.append(alias[cand])
        for palabra in cand.split("_"):
            if len(palabra) >= 4:
                candidatos.append(palabra)

    for cand in candidatos:
        if cand in archivos_por_stem:
            return f"catalogo/portadas/{archivos_por_stem[cand]}"

    return None


def _guardar_archivo_portada(archivo_subido, codigo, titulo_libro):
    if not archivo_subido:
        return
    PORTADAS_DIR.mkdir(parents=True, exist_ok=True)
    ext = Path(archivo_subido.name).suffix.lower()
    if ext not in (".jpg", ".jpeg", ".png", ".webp"):
        ext = ".jpg"
    base = _normalizar_slug(codigo) or _normalizar_slug(titulo_libro) or "portada"
    destino = PORTADAS_DIR / f"{base}{ext}"
    with open(destino, "wb") as f:
        for chunk in archivo_subido.chunks():
            f.write(chunk)


def _siguiente_matricula(Alumno):
    total = Alumno.objects.count() + 1
    while True:
        candidata = f"S21{total:03d}"
        campos = {f.name for f in Alumno._meta.get_fields()}
        if "matricula" in campos:
            if not Alumno.objects.filter(matricula=candidata).exists():
                return candidata
        else:
            tabla_db = Alumno._meta.db_table
            try:
                with connection.cursor() as cursor:
                    cursor.execute(
                        f"SELECT 1 FROM `{tabla_db}` WHERE matricula = %s LIMIT 1",
                        [candidata],
                    )
                    if not cursor.fetchone():
                        return candidata
            except Exception:
                return candidata
        total += 1


def _guardar_ubicacion_en_bd(alumno_ref, direccion="", municipio="", estado=""):
    if not alumno_ref:
        return
    try:
        Alumno = apps.get_model("catalogo", "Alumno")
    except LookupError:
        Alumno = None
    if not Alumno:
        return

    alumno_id = alumno_ref.pk if hasattr(alumno_ref, "pk") else alumno_ref
    campos = {f.name for f in Alumno._meta.get_fields()}

    if hasattr(alumno_ref, "pk"):
        actualizado = False
        if "direccion" in campos and direccion:
            alumno_ref.direccion = direccion
            actualizado = True
        if "municipio" in campos and municipio:
            alumno_ref.municipio = municipio
            actualizado = True
        if "estado" in campos and estado:
            alumno_ref.estado = estado
            actualizado = True
        if actualizado:
            alumno_ref.save()

    tabla_db = Alumno._meta.db_table
    try:
        with connection.cursor() as cursor:
            cursor.execute(f"SHOW COLUMNS FROM `{tabla_db}`")
            cols_db = {row[0] for row in cursor.fetchall()}
            pk_col = Alumno._meta.pk.column if hasattr(Alumno._meta, "pk") else "id_alumno"

            sets = []
            vals = []
            if "direccion" in cols_db and direccion:
                sets.append("`direccion` = %s")
                vals.append(direccion)
            if "municipio" in cols_db and municipio:
                sets.append("`municipio` = %s")
                vals.append(municipio)
            if "estado" in cols_db and estado:
                sets.append("`estado` = %s")
                vals.append(estado)

            if sets and alumno_id is not None:
                vals.append(alumno_id)
                cursor.execute(
                    f"UPDATE `{tabla_db}` SET {', '.join(sets)} WHERE `{pk_col}` = %s",
                    vals,
                )
    except Exception:
        pass


def _sincronizar_alumno(
    user_obj,
    nombre_completo="",
    email="",
    matricula="",
    direccion="",
    municipio="",
    estado="",
):
    try:
        Alumno = apps.get_model("catalogo", "Alumno")
    except LookupError:
        return None

    if not Alumno:
        return None

    nombre_final = (nombre_completo or user_obj.get_full_name() or user_obj.username).strip()
    correo_final = (email or user_obj.email or f"{user_obj.username}@alumno.edu.mx").strip()
    matricula_final = (matricula or "").strip().upper() or _siguiente_matricula(Alumno)

    campos = {f.name for f in Alumno._meta.get_fields()}
    resultado = None

    if "matricula" in campos:
        existente = Alumno.objects.filter(matricula__iexact=matricula_final).first()
        if not existente and "correo" in campos and email:
            existente = Alumno.objects.filter(correo__iexact=correo_final).first()
        if not existente and "nombre" in campos:
            existente = Alumno.objects.filter(nombre__iexact=nombre_final).first()
        if not existente:
            existente = Alumno.objects.first()

        if existente:
            if not user_obj.is_superuser and not user_obj.is_staff:
                if "nombre" in campos and nombre_completo:
                    existente.nombre = nombre_final
                if "correo" in campos and email:
                    existente.correo = correo_final
                existente.save()
            resultado = existente
        else:
            datos = {}
            if "nombre" in campos:
                datos["nombre"] = nombre_final
            if "correo" in campos:
                datos["correo"] = correo_final
            datos["matricula"] = matricula_final

            for _ in range(5):
                try:
                    resultado = Alumno.objects.create(**datos)
                    break
                except IntegrityError:
                    datos["matricula"] = _siguiente_matricula(Alumno)
            if not resultado:
                resultado = Alumno.objects.first()
    else:
        tabla_db = Alumno._meta.db_table
        with connection.cursor() as cursor:
            cursor.execute(f"SHOW COLUMNS FROM `{tabla_db}`")
            columnas_db = {row[0] for row in cursor.fetchall()}

            if "matricula" in columnas_db:
                cursor.execute(
                    f"SELECT id_alumno FROM `{tabla_db}` WHERE LOWER(matricula) = LOWER(%s) LIMIT 1",
                    [matricula_final],
                )
                fila = cursor.fetchone()
                if fila:
                    resultado = Alumno.objects.filter(pk=fila[0]).first() or fila[0]

                if not resultado and correo_final and "correo" in columnas_db:
                    cursor.execute(
                        f"SELECT id_alumno FROM `{tabla_db}` WHERE LOWER(correo) = LOWER(%s) LIMIT 1",
                        [correo_final],
                    )
                    fila = cursor.fetchone()
                    if fila:
                        resultado = Alumno.objects.filter(pk=fila[0]).first() or fila[0]

                if not resultado:
                    for _ in range(5):
                        try:
                            cols = ["nombre", "matricula"]
                            vals = [nombre_final, matricula_final]
                            if "correo" in columnas_db:
                                cols.append("correo")
                                vals.append(correo_final)
                            placeholders = ", ".join(["%s"] * len(cols))
                            cols_sql = ", ".join([f"`{c}`" for c in cols])
                            cursor.execute(
                                f"INSERT INTO `{tabla_db}` ({cols_sql}) VALUES ({placeholders})",
                                vals,
                            )
                            nuevo_id = cursor.lastrowid
                            resultado = Alumno.objects.filter(pk=nuevo_id).first() or nuevo_id
                            break
                        except IntegrityError:
                            matricula_final = _siguiente_matricula(Alumno)

            if not resultado:
                cursor.execute(f"SELECT id_alumno FROM `{tabla_db}` ORDER BY id_alumno ASC LIMIT 1")
                fila_primera = cursor.fetchone()
                if fila_primera:
                    resultado = Alumno.objects.filter(pk=fila_primera[0]).first() or fila_primera[0]

    _guardar_ubicacion_en_bd(resultado, direccion=direccion, municipio=municipio, estado=estado)
    return resultado


def _guardar_ubicacion_sesion(request, user_id, direccion="", municipio="", estado=""):
    ubicaciones = request.session.get("usuarios_ubicacion", {})
    actual = ubicaciones.get(str(user_id), {})
    ubicaciones[str(user_id)] = {
        "direccion": (direccion or actual.get("direccion") or "").strip(),
        "municipio": (municipio or actual.get("municipio") or "").strip(),
        "estado": (estado or actual.get("estado") or "").strip(),
    }
    request.session["usuarios_ubicacion"] = ubicaciones
    request.session.modified = True


def _aplicar_penalizacion_usuario(request, user_id, dias_penalizacion, motivo, forzar_duracion=False):
    if not user_id:
        return
    hoy = timezone.now().date()
    dias_limpios = max(int(dias_penalizacion or 1), 1)
    nueva_fecha_fin = hoy + timedelta(days=dias_limpios)

    penalizaciones = request.session.get("usuarios_penalizaciones", {})
    if not forzar_duracion:
        actual = penalizaciones.get(str(user_id))
        if actual and actual.get("hasta"):
            try:
                fecha_actual = date.fromisoformat(actual["hasta"])
                if fecha_actual > nueva_fecha_fin:
                    nueva_fecha_fin = fecha_actual
            except ValueError:
                pass

    penalizaciones[str(user_id)] = {
        "hasta": nueva_fecha_fin.isoformat(),
        "hasta_fmt": nueva_fecha_fin.strftime("%d/%m/%Y"),
        "motivo": (motivo or "Penalización aplicada por administración.").strip(),
    }
    request.session["usuarios_penalizaciones"] = penalizaciones
    request.session.modified = True


def _quitar_penalizacion_usuario(request, user_id):
    if not user_id:
        return
    penalizaciones = request.session.get("usuarios_penalizaciones", {})
    if str(user_id) in penalizaciones:
        penalizaciones.pop(str(user_id), None)
        request.session["usuarios_penalizaciones"] = penalizaciones
        request.session.modified = True


def _obtener_penalizacion_activa(request, user_id):
    if not user_id:
        return None
    hoy = timezone.now().date()
    penalizaciones = request.session.get("usuarios_penalizaciones", {})
    registro = penalizaciones.get(str(user_id))
    if not registro or not registro.get("hasta"):
        return None

    try:
        fecha_fin = date.fromisoformat(registro["hasta"])
    except ValueError:
        penalizaciones.pop(str(user_id), None)
        request.session["usuarios_penalizaciones"] = penalizaciones
        request.session.modified = True
        return None

    if hoy <= fecha_fin:
        dias_restantes = max((fecha_fin - hoy).days, 1)
        return {
            "hasta": fecha_fin.isoformat(),
            "hasta_fmt": fecha_fin.strftime("%d/%m/%Y"),
            "dias_restantes": dias_restantes,
            "motivo": registro.get("motivo") or "Penalización activa",
        }

    penalizaciones.pop(str(user_id), None)
    request.session["usuarios_penalizaciones"] = penalizaciones
    request.session.modified = True
    return None


def _procesar_vencimientos_y_recordatorios(request, user_obj):
    hoy = timezone.now().date()
    prestamos_por_usuario = request.session.get("prestamos_por_usuario", {})
    detalles_sesion = request.session.get("prestamos_detalles", {})
    prestados_sesion = request.session.get("prestamos_activos_count", {})

    recordatorios = []
    tiene_vencido_sin_devolver = False
    modificado = False

    for libro_key, usuarios_ids in list(prestamos_por_usuario.items()):
        if not libro_key.isdigit():
            continue
        ejemplar = Ejemplar.objects.filter(pk=int(libro_key)).first()
        if not ejemplar:
            continue

        for uid in list(usuarios_ids):
            detalle_key = f"{libro_key}:{uid}"
            det = detalles_sesion.get(detalle_key)
            if not det or not det.get("fecha_devolucion_iso"):
                continue

            try:
                fecha_lim = date.fromisoformat(det["fecha_devolucion_iso"])
            except ValueError:
                continue

            dias_pasados = (hoy - fecha_lim).days
            dias_restantes = (fecha_lim - hoy).days

            if dias_pasados > DIAS_GRACIA_AUTO_DEVOLUCION:
                actuales = max(int(prestados_sesion.get(libro_key, 1)) - 1, 0)
                if actuales == 0:
                    prestados_sesion.pop(libro_key, None)
                else:
                    prestados_sesion[libro_key] = actuales

                ejemplar.estado = "Disponible"
                ejemplar.save()

                usuarios_restantes = [x for x in usuarios_ids if str(x) != str(uid)]
                if usuarios_restantes:
                    prestamos_por_usuario[libro_key] = usuarios_restantes
                else:
                    prestamos_por_usuario.pop(libro_key, None)

                detalles_sesion.pop(detalle_key, None)
                _aplicar_penalizacion_usuario(
                    request,
                    uid,
                    dias_penalizacion=30,
                    motivo=f"No devolviste '{ejemplar.titulo_libro}' más de 7 días después de su fecha límite ({fecha_lim.strftime('%d/%m/%Y')}). Se devolvió automáticamente.",
                )
                if str(uid) == str(user_obj.pk):
                    recordatorios.append(
                        {
                            "tipo": "auto_devuelto",
                            "titulo": ejemplar.titulo_libro,
                            "mensaje": f"El libro '{ejemplar.titulo_libro}' superó el límite de devolución por más de 7 días: se devolvió automáticamente y tienes 1 mes sin poder pedir préstamos.",
                        }
                    )
                modificado = True
            elif dias_pasados > 0:
                if str(uid) == str(user_obj.pk):
                    tiene_vencido_sin_devolver = True
                    recordatorios.append(
                        {
                            "tipo": "vencido",
                            "titulo": ejemplar.titulo_libro,
                            "mensaje": f"¡Recordatorio urgente! '{ejemplar.titulo_libro}' venció el {fecha_lim.strftime('%d/%m/%Y')} ({dias_pasados} día(s) de retraso). Devuélvelo cuanto antes para poder pedir nuevos libros.",
                        }
                    )
            elif dias_restantes == 0:
                if str(uid) == str(user_obj.pk):
                    recordatorios.append(
                        {
                            "tipo": "hoy",
                            "titulo": ejemplar.titulo_libro,
                            "mensaje": f"Recordatorio: hoy ({fecha_lim.strftime('%d/%m/%Y')}) vence el plazo de devolución de '{ejemplar.titulo_libro}'.",
                        }
                    )
            elif dias_restantes <= 2:
                if str(uid) == str(user_obj.pk):
                    recordatorios.append(
                        {
                            "tipo": "proximo",
                            "titulo": ejemplar.titulo_libro,
                            "mensaje": f"Recordatorio: te quedan {dias_restantes} día(s) para devolver '{ejemplar.titulo_libro}' (límite: {fecha_lim.strftime('%d/%m/%Y')}).",
                        }
                    )

    if modificado:
        request.session["prestamos_por_usuario"] = prestamos_por_usuario
        request.session["prestamos_detalles"] = detalles_sesion
        request.session["prestamos_activos_count"] = prestados_sesion
        request.session.modified = True

    penalizacion_activa = _obtener_penalizacion_activa(request, user_obj.pk)
    return {
        "recordatorios": recordatorios,
        "tiene_vencido_sin_devolver": tiene_vencido_sin_devolver,
        "penalizacion_activa": penalizacion_activa,
    }


def _contar_prestamos_activos_usuario(request, user_obj):
    prestamos_por_usuario = request.session.get("prestamos_por_usuario", {})
    total = 0
    for usuarios_ids in prestamos_por_usuario.values():
        if user_obj.pk in usuarios_ids or str(user_obj.pk) in [str(x) for x in usuarios_ids]:
            total += 1
    return total


def _registrar_prestamo(
    ejemplar,
    user_obj,
    fecha_prestamo=None,
    fecha_devolucion_est=None,
    estado_entrega="Buen estado",
    observaciones="",
):
    try:
        Prestamo = apps.get_model("catalogo", "Prestamo")
        Alumno = apps.get_model("catalogo", "Alumno")
    except LookupError:
        return

    if not Prestamo:
        return

    alumno_ref = _sincronizar_alumno(user_obj, email=user_obj.email)
    alumno_obj = None

    if hasattr(alumno_ref, "pk"):
        alumno_obj = alumno_ref
    elif alumno_ref is not None and Alumno:
        alumno_obj = Alumno.objects.filter(pk=alumno_ref).first()

    if not alumno_obj and Alumno:
        alumno_obj = Alumno.objects.first()

    f_inicio = fecha_prestamo or timezone.now().date()
    f_fin = fecha_devolucion_est or (f_inicio + timedelta(days=MAX_DIAS_PRESTAMO))

    campos = {f.name for f in Prestamo._meta.get_fields()}
    datos = {}

    if "ejemplar" in campos:
        datos["ejemplar"] = ejemplar
    if "id_ejemplar" in campos:
        datos["id_ejemplar"] = ejemplar
    if "alumno" in campos and alumno_obj:
        datos["alumno"] = alumno_obj
    if "id_alumno" in campos and alumno_obj:
        datos["id_alumno"] = alumno_obj
    if "usuario" in campos:
        datos["usuario"] = user_obj
    elif "user" in campos:
        datos["user"] = user_obj
    if "fecha_prestamo" in campos:
        datos["fecha_prestamo"] = f_inicio
    elif "fecha_inicio" in campos:
        datos["fecha_inicio"] = f_inicio
    if "fecha_limite" in campos:
        datos["fecha_limite"] = f_fin
    elif "fecha_entrega" in campos:
        datos["fecha_entrega"] = f_fin
    elif "fecha_devolucion_estimada" in campos:
        datos["fecha_devolucion_estimada"] = f_fin
    if "estado" in campos:
        datos["estado"] = "Activo"
    if "observaciones" in campos and observaciones:
        datos["observaciones"] = observaciones
    if "estado_entrega" in campos and estado_entrega:
        datos["estado_entrega"] = estado_entrega

    if datos:
        Prestamo.objects.create(**datos)


def _prestamo_pertenece_a_usuario(prestamo, user_obj, pcampos):
    if not prestamo or not user_obj or not user_obj.is_authenticated:
        return False
    if "usuario" in pcampos and prestamo.usuario_id == user_obj.pk:
        return True
    if "user" in pcampos and prestamo.user_id == user_obj.pk:
        return True
    if "alumno" in pcampos and prestamo.alumno:
        alumno_obj = prestamo.alumno
        acampo = {f.name for f in alumno_obj._meta.get_fields()}
        if "correo" in acampo and alumno_obj.correo and user_obj.email:
            if alumno_obj.correo.strip().lower() == user_obj.email.strip().lower():
                return True
        if "nombre" in acampo and alumno_obj.nombre:
            nombre_al = alumno_obj.nombre.strip().lower()
            candidatos_u = {
                user_obj.username.strip().lower(),
                user_obj.get_full_name().strip().lower(),
            }
            candidatos_u.discard("")
            if nombre_al in candidatos_u:
                return True
    return False


def _usuario_tiene_prestamo_activo(request, ejemplar):
    key = str(ejemplar.pk)
    prestamos_por_usuario = request.session.get("prestamos_por_usuario", {})
    usuarios_key = prestamos_por_usuario.get(key, [])
    if request.user.pk in usuarios_key or str(request.user.pk) in [str(x) for x in usuarios_key]:
        return True

    try:
        Prestamo = apps.get_model("catalogo", "Prestamo")
    except LookupError:
        Prestamo = None

    if Prestamo:
        pcampos = {f.name for f in Prestamo._meta.get_fields()}
        filtro = {"ejemplar": ejemplar} if "ejemplar" in pcampos else {}
        if "fecha_devolucion" in pcampos:
            filtro["fecha_devolucion__isnull"] = True
        elif "estado" in pcampos:
            filtro["estado"] = "Activo"

        qs = Prestamo.objects.filter(**filtro).order_by("-pk") if filtro else Prestamo.objects.none()
        for p in qs:
            if _prestamo_pertenece_a_usuario(p, request.user, pcampos):
                return True

    return False


def _dueno_prestamo_y_marcar_devuelto(request, ejemplar, estado_devolucion="Bueno", nota_devolucion=""):
    key = str(ejemplar.pk)
    prestamos_por_usuario = request.session.get("prestamos_por_usuario", {})
    usuarios_key = [int(x) for x in prestamos_por_usuario.get(key, []) if str(x).isdigit()]

    dueno_user_id = usuarios_key[-1] if usuarios_key else None
    prestamo_activo = None

    try:
        Prestamo = apps.get_model("catalogo", "Prestamo")
    except LookupError:
        Prestamo = None

    if Prestamo:
        pcampos = {f.name for f in Prestamo._meta.get_fields()}
        filtro = {"ejemplar": ejemplar} if "ejemplar" in pcampos else {}
        if "fecha_devolucion" in pcampos:
            filtro["fecha_devolucion__isnull"] = True
        elif "estado" in pcampos:
            filtro["estado"] = "Activo"

        if filtro:
            prestamo_activo = Prestamo.objects.filter(**filtro).order_by("-pk").first()
        if prestamo_activo:
            if "usuario" in pcampos and prestamo_activo.usuario_id:
                dueno_user_id = prestamo_activo.usuario_id
            elif "user" in pcampos and prestamo_activo.user_id:
                dueno_user_id = prestamo_activo.user_id
            elif "alumno" in pcampos and prestamo_activo.alumno:
                alumno_obj = prestamo_activo.alumno
                acampo = {f.name for f in alumno_obj._meta.get_fields()}
                if "correo" in acampo and alumno_obj.correo:
                    u_match = User.objects.filter(email__iexact=alumno_obj.correo).first()
                    if u_match:
                        dueno_user_id = u_match.pk
                if not dueno_user_id and "nombre" in acampo and alumno_obj.nombre:
                    u_match = User.objects.filter(username__iexact=alumno_obj.nombre).first()
                    if not u_match:
                        u_match = User.objects.filter(
                            Q(first_name__icontains=alumno_obj.nombre)
                            | Q(last_name__icontains=alumno_obj.nombre)
                        ).first()
                    if u_match:
                        dueno_user_id = u_match.pk

    if not _es_admin(request.user):
        if request.user.pk not in usuarios_key and (dueno_user_id is None or int(dueno_user_id) != request.user.pk):
            return False, "solo_dueno_puede_devolver"

    if prestamo_activo:
        pcampos = {f.name for f in Prestamo._meta.get_fields()}
        if "fecha_devolucion" in pcampos:
            prestamo_activo.fecha_devolucion = timezone.now().date()
        if "estado" in pcampos:
            prestamo_activo.estado = "Devuelto"
        if "estado_devolucion" in pcampos:
            prestamo_activo.estado_devolucion = estado_devolucion
        if "observaciones" in pcampos and nota_devolucion:
            actual_obs = getattr(prestamo_activo, "observaciones", "") or ""
            prestamo_activo.observaciones = f"{actual_obs} | Devolución ({estado_devolucion}): {nota_devolucion}".strip(" |")
        prestamo_activo.save()

    usuario_afectado = dueno_user_id or request.user.pk
    if estado_devolucion == "Malo":
        detalle_daño = f": {nota_devolucion}" if nota_devolucion else "."
        _aplicar_penalizacion_usuario(
            request,
            usuario_afectado,
            dias_penalizacion=7,
            motivo=f"Devolviste '{ejemplar.titulo_libro}' en mal estado{detalle_daño} Penalización de 1 semana sin poder pedir préstamos.",
        )

    if request.user.pk in usuarios_key:
        usuarios_key.remove(request.user.pk)
    elif _es_admin(request.user) and usuarios_key:
        usuarios_key.pop()

    if usuarios_key:
        prestamos_por_usuario[key] = usuarios_key
    else:
        prestamos_por_usuario.pop(key, None)

    detalles_sesion = request.session.get("prestamos_detalles", {})
    detalles_sesion.pop(f"{key}:{request.user.pk}", None)
    request.session["prestamos_detalles"] = detalles_sesion
    request.session["prestamos_por_usuario"] = prestamos_por_usuario
    request.session.modified = True
    return True, None


def _obtener_total_copias(request, e):
    campos = {f.name for f in Ejemplar._meta.get_fields()}
    if "cantidad" in campos and e.cantidad is not None:
        return max(int(e.cantidad), 0)
    if "ejemplares" in campos and e.ejemplares is not None:
        return max(int(e.ejemplares), 0)

    cantidades_sesion = request.session.get("ejemplares_cantidad", {})
    if str(e.pk) in cantidades_sesion:
        return max(int(cantidades_sesion[str(e.pk)]), 0)

    return 1 if e.estado == "Disponible" else 0


def _info_ejemplar(request, e, prestados_sesion=None, estado_usuario=None):
    prestados_sesion = prestados_sesion or {}
    estado_usuario = estado_usuario or {}
    total_copias = _obtener_total_copias(request, e)
    key = str(e.pk)

    prestados_actuales = int(prestados_sesion.get(key, 0))
    if prestados_actuales > total_copias:
        prestados_actuales = total_copias

    disponibles = max(total_copias - prestados_actuales, 0)
    es_dueno = _usuario_tiene_prestamo_activo(request, e)
    total_prestamos_usuario = _contar_prestamos_activos_usuario(request, request.user)

    bloqueado_penalizacion = bool(estado_usuario.get("penalizacion_activa"))
    bloqueado_vencido = bool(estado_usuario.get("tiene_vencido_sin_devolver"))

    puede_prestar = (
        disponibles > 0
        and not es_dueno
        and total_prestamos_usuario < MAX_PRESTAMOS_POR_USUARIO
        and not bloqueado_penalizacion
        and not bloqueado_vencido
    )
    puede_devolver = (prestados_actuales > 0 or e.estado == "Prestado") and (_es_admin(request.user) or es_dueno)

    detalles_sesion = request.session.get("prestamos_detalles", {})
    detalle_usuario = detalles_sesion.get(f"{key}:{request.user.pk}")

    return {
        "obj": e,
        "portada_static": _buscar_portada_static(e),
        "total_copias": total_copias,
        "disponibles": disponibles,
        "prestados_actuales": prestados_actuales,
        "es_dueno_actual": es_dueno,
        "puede_prestar": puede_prestar,
        "puede_devolver": puede_devolver,
        "detalle_prestamo": detalle_usuario,
        "limite_alcanzado": total_prestamos_usuario >= MAX_PRESTAMOS_POR_USUARIO,
        "bloqueado_penalizacion": bloqueado_penalizacion,
        "bloqueado_vencido": bloqueado_vencido,
    }


def login_view(request):
    if request.user.is_authenticated:
        return redirect("lista_catalogo")

    error = None
    tipo_cuenta = "alumno"
    form_data = {"username": ""}

    if request.method == "POST":
        username = (request.POST.get("username") or "").strip()
        password = request.POST.get("password") or ""
        tipo_cuenta = (request.POST.get("tipo_cuenta") or "alumno").strip().lower()
        codigo_admin = (request.POST.get("codigo_admin") or "").strip()

        form_data = {"username": username}

        if not username or not password:
            error = "Por favor escribe tu usuario y contraseña."
        elif tipo_cuenta == "admin" and codigo_admin != CODIGO_ADMIN_SECRETO:
            error = "El código de administrador es incorrecto."
        else:
            user = authenticate(request, username=username, password=password)
            if user is not None:
                if tipo_cuenta == "admin":
                    user.is_staff = True
                    user.is_superuser = True
                    user.save(update_fields=["is_staff", "is_superuser"])
                else:
                    _sincronizar_alumno(user, email=user.email)

                login(request, user)
                next_url = request.GET.get("next") or "lista_catalogo"
                return redirect(next_url)
            error = "Usuario o contraseña incorrectos."

    return render(
        request,
        "catalogo/lista.html",
        {
            "mostrar_login": True,
            "modo_registro": False,
            "error": error,
            "tipo_cuenta": tipo_cuenta,
            "form_data": form_data,
        },
    )


def registro_view(request):
    if request.user.is_authenticated:
        return redirect("lista_catalogo")

    error = None
    tipo_cuenta = "alumno"
    if request.method == "POST":
        username = (request.POST.get("username") or "").strip()
        nombre_completo = (request.POST.get("nombre_completo") or "").strip()
        email = (request.POST.get("email") or "").strip()
        matricula = (request.POST.get("matricula") or "").strip()
        direccion = (request.POST.get("direccion") or "").strip()
        municipio = (request.POST.get("municipio") or "").strip()
        estado = (request.POST.get("estado") or "").strip()
        password = request.POST.get("password") or ""
        password2 = request.POST.get("password2") or ""
        tipo_cuenta = (request.POST.get("tipo_cuenta") or "alumno").strip().lower()
        codigo_admin = (request.POST.get("codigo_admin") or "").strip()

        if not username or not password or not password2:
            error = "Todos los campos obligatorios deben completarse."
        elif tipo_cuenta == "alumno" and not matricula:
            error = "La matrícula es obligatoria para registrar un alumno."
        elif len(username) < 3:
            error = "El usuario debe tener al menos 3 caracteres."
        elif len(password) < 4:
            error = "La contraseña debe tener al menos 4 caracteres."
        elif password != password2:
            error = "Las contraseñas no coinciden."
        elif tipo_cuenta == "admin" and codigo_admin != CODIGO_ADMIN_SECRETO:
            error = "El código de administrador es incorrecto para crear cuenta admin."
        elif User.objects.filter(username=username).exists():
            error = "Ese nombre de usuario ya está registrado."
        else:
            partes = nombre_completo.split(" ", 1)
            user = User.objects.create_user(
                username=username,
                email=email,
                password=password,
                first_name=partes[0] if partes and partes[0] else "",
                last_name=partes[1] if len(partes) > 1 else "",
            )
            if tipo_cuenta == "admin":
                user.is_staff = True
                user.is_superuser = True
                user.save(update_fields=["is_staff", "is_superuser"])
            else:
                _sincronizar_alumno(
                    user,
                    nombre_completo=nombre_completo,
                    email=email,
                    matricula=matricula,
                    direccion=direccion,
                    municipio=municipio,
                    estado=estado,
                )

            login(request, user)
            _guardar_ubicacion_sesion(
                request,
                user.pk,
                direccion=direccion,
                municipio=municipio,
                estado=estado,
            )
            return redirect("lista_catalogo")

    return render(
        request,
        "catalogo/lista.html",
        {
            "mostrar_login": True,
            "modo_registro": True,
            "error": error,
            "tipo_cuenta": tipo_cuenta,
        },
    )


def logout_view(request):
    logout(request)
    return redirect("login")


def _guardar_categorias(ejemplar, categoria_ids, nueva_categoria_nombre):
    ids_limpios = []
    for raw_id in categoria_ids:
        if str(raw_id).isdigit():
            ids_limpios.append(int(raw_id))

    nombre_nueva = (nueva_categoria_nombre or "").strip()
    if nombre_nueva:
        cat_nueva, _ = Categoria.objects.get_or_create(nombre=nombre_nueva)
        if cat_nueva.pk not in ids_limpios:
            ids_limpios.append(cat_nueva.pk)

    CategoriaLibro.objects.filter(ejemplar=ejemplar).delete()
    for cat_id in ids_limpios:
        CategoriaLibro.objects.create(ejemplar=ejemplar, categoria_id=cat_id)


@login_required
def lista_catalogo(request):
    estado_usuario = _procesar_vencimientos_y_recordatorios(request, request.user)

    seccion = (request.GET.get("seccion") or "catalogo").strip()
    if seccion not in ("catalogo", "categorias", "prestamos", "usuarios"):
        seccion = "catalogo"

    if seccion == "usuarios" and not _es_admin(request.user):
        return redirect(_url_catalogo(seccion="catalogo", error="sin_permiso"))

    q = (request.GET.get("q") or "").strip()
    categoria_id = (request.GET.get("categoria") or "").strip()
    detalle_id = (request.GET.get("detalle") or "").strip()
    abrir_prestamo = (request.GET.get("abrir_prestamo") or "").strip() in ("1", "true", "yes")
    editar_id = (request.GET.get("editar") or "").strip()
    editar_usuario_id = (request.GET.get("editar_usuario") or "").strip()

    todos_ejemplares = Ejemplar.objects.prefetch_related("categorias").order_by("id_ejemplar")
    ejemplares = todos_ejemplares

    if q and seccion != "usuarios":
        ejemplares = ejemplares.filter(
            Q(titulo_libro__icontains=q)
            | Q(autor__icontains=q)
            | Q(codigo__icontains=q)
            | Q(categorias__nombre__icontains=q)
        ).distinct()

    if categoria_id.isdigit() and seccion in ("catalogo", "categorias"):
        ejemplares = ejemplares.filter(categorias__id_categoria=int(categoria_id)).distinct()

    prestados_sesion = request.session.get("prestamos_activos_count", {})
    tarjetas_ejemplares = [
        _info_ejemplar(request, e, prestados_sesion, estado_usuario=estado_usuario)
        for e in ejemplares
    ]

    if seccion == "prestamos":
        if _es_admin(request.user):
            tarjetas_ejemplares = [t for t in tarjetas_ejemplares if t["prestados_actuales"] > 0 or t["obj"].estado == "Prestado"]
        else:
            tarjetas_ejemplares = [t for t in tarjetas_ejemplares if t["es_dueno_actual"]]

    libro_detalle = None
    if detalle_id.isdigit():
        obj_det = Ejemplar.objects.prefetch_related("categorias").filter(pk=int(detalle_id)).first()
        if obj_det:
            libro_detalle = _info_ejemplar(request, obj_det, prestados_sesion, estado_usuario=estado_usuario)

    ejemplar_editar = None
    seleccionadas = []
    if editar_id.isdigit() and _es_admin(request.user):
        ejemplar_editar = Ejemplar.objects.filter(pk=int(editar_id)).first()
        if ejemplar_editar:
            seleccionadas = list(ejemplar_editar.categorias.values_list("pk", flat=True))

    usuarios_qs = User.objects.order_by("id")
    if q and seccion == "usuarios":
        usuarios_qs = usuarios_qs.filter(
            Q(username__icontains=q)
            | Q(first_name__icontains=q)
            | Q(last_name__icontains=q)
            | Q(email__icontains=q)
        )

    ubicaciones_sesion = request.session.get("usuarios_ubicacion", {})
    usuarios_filas = []
    for u in usuarios_qs:
        ub = ubicaciones_sesion.get(str(u.pk), {})
        pen = _obtener_penalizacion_activa(request, u.pk)
        usuarios_filas.append(
            {
                "obj": u,
                "direccion": ub.get("direccion") or "",
                "municipio": ub.get("municipio") or "",
                "estado": ub.get("estado") or "",
                "penalizacion": pen,
            }
        )

    usuario_editar = None
    usuario_editar_extra = {"direccion": "", "municipio": "", "estado": ""}
    if editar_usuario_id.isdigit() and _es_admin(request.user):
        usuario_editar = User.objects.filter(pk=int(editar_usuario_id)).first()
        if usuario_editar:
            ub_edit = ubicaciones_sesion.get(str(usuario_editar.pk), {})
            usuario_editar_extra = {
                "direccion": ub_edit.get("direccion") or "",
                "municipio": ub_edit.get("municipio") or "",
                "estado": ub_edit.get("estado") or "",
            }

    categorias = Categoria.objects.order_by("nombre")

    todas_tarjetas = [
        _info_ejemplar(request, e, prestados_sesion, estado_usuario=estado_usuario)
        for e in todos_ejemplares
    ]
    total_libros = todos_ejemplares.count()
    total_disponibles = sum(t["disponibles"] for t in todas_tarjetas)
    total_prestados = sum(t["prestados_actuales"] for t in todas_tarjetas)

    total_usuarios = User.objects.count()
    usuarios_activos = User.objects.filter(is_active=True).count()
    superusuarios = User.objects.filter(is_superuser=True).count()

    hoy = timezone.now().date()
    max_devolucion = hoy + timedelta(days=MAX_DIAS_PRESTAMO)

    return render(
        request,
        "catalogo/lista.html",
        {
            "seccion": seccion,
            "es_admin": _es_admin(request.user),
            "ejemplares": ejemplares,
            "tarjetas_ejemplares": tarjetas_ejemplares,
            "categorias": categorias,
            "libro_detalle": libro_detalle,
            "mostrar_form_prestamo": abrir_prestamo,
            "ejemplar_editar": ejemplar_editar,
            "seleccionadas": seleccionadas,
            "usuarios_lista": usuarios_qs,
            "usuarios_filas": usuarios_filas,
            "usuario_editar": usuario_editar,
            "usuario_editar_extra": usuario_editar_extra,
            "q": q,
            "categoria_seleccionada": categoria_id,
            "error": request.GET.get("error"),
            "hoy_iso": hoy.isoformat(),
            "max_devolucion_iso": max_devolucion.isoformat(),
            "prestamos_usuario_actual": _contar_prestamos_activos_usuario(request, request.user),
            "max_prestamos_usuario": MAX_PRESTAMOS_POR_USUARIO,
            "recordatorios": estado_usuario["recordatorios"],
            "penalizacion_activa": estado_usuario["penalizacion_activa"],
            "tiene_vencido_sin_devolver": estado_usuario["tiene_vencido_sin_devolver"],
            "total_libros": total_libros,
            "total_ejemplares": total_libros,
            "total_disponibles": total_disponibles,
            "total_prestados": total_prestados,
            "total_usuarios": total_usuarios,
            "usuarios_activos": usuarios_activos,
            "superusuarios": superusuarios,
        },
    )


@login_required
def insertar_ejemplar(request):
    if not _es_admin(request.user):
        return redirect(_url_catalogo(error="sin_permiso"))
    if request.method != "POST":
        return redirect("lista_catalogo")

    codigo = (request.POST.get("codigo") or "").strip()
    titulo_libro = (request.POST.get("titulo_libro") or "").strip()
    autor = (request.POST.get("autor") or "").strip()
    estado = request.POST.get("estado") or "Disponible"
    if estado not in ("Disponible", "Prestado"):
        estado = "Disponible"

    raw_cantidad = (request.POST.get("cantidad") or "1").strip()
    cantidad = int(raw_cantidad) if raw_cantidad.isdigit() and int(raw_cantidad) >= 0 else 1

    if not codigo or not titulo_libro:
        return redirect(_url_catalogo(error="campos_obligatorios"))

    if Ejemplar.objects.filter(codigo__iexact=codigo).exists():
        return redirect(_url_catalogo(error="codigo_duplicado"))

    campos = {f.name for f in Ejemplar._meta.get_fields()}
    datos = {
        "codigo": codigo,
        "titulo_libro": titulo_libro,
        "autor": autor,
        "estado": "Prestado" if cantidad == 0 else estado,
    }
    if "cantidad" in campos:
        datos["cantidad"] = cantidad
    elif "ejemplares" in campos:
        datos["ejemplares"] = cantidad

    try:
        ejemplar = Ejemplar.objects.create(**datos)
    except IntegrityError:
        return redirect(_url_catalogo(error="codigo_duplicado"))

    if "cantidad" not in campos and "ejemplares" not in campos:
        cantidades_sesion = request.session.get("ejemplares_cantidad", {})
        cantidades_sesion[str(ejemplar.pk)] = cantidad
        request.session["ejemplares_cantidad"] = cantidades_sesion
        request.session.modified = True

    archivo_portada = request.FILES.get("portada_archivo")
    if archivo_portada:
        _guardar_archivo_portada(archivo_portada, codigo, titulo_libro)

    _guardar_categorias(
        ejemplar,
        request.POST.getlist("categorias"),
        request.POST.get("nueva_categoria"),
    )
    return redirect("lista_catalogo")


@login_required
def editar_ejemplar(request, pk):
    if not _es_admin(request.user):
        return redirect(_url_catalogo(error="sin_permiso"))
    ejemplar = get_object_or_404(Ejemplar, pk=pk)

    if request.method != "POST":
        return redirect(_url_catalogo(editar=ejemplar.pk))

    codigo = (request.POST.get("codigo") or "").strip()
    titulo_libro = (request.POST.get("titulo_libro") or "").strip()
    autor = (request.POST.get("autor") or "").strip()
    estado = request.POST.get("estado") or "Disponible"
    if estado not in ("Disponible", "Prestado"):
        estado = "Disponible"

    raw_cantidad = (request.POST.get("cantidad") or "").strip()

    if not codigo or not titulo_libro:
        return redirect(_url_catalogo(editar=ejemplar.pk, error="campos_obligatorios"))

    if Ejemplar.objects.filter(codigo__iexact=codigo).exclude(pk=ejemplar.pk).exists():
        return redirect(_url_catalogo(editar=ejemplar.pk, error="codigo_duplicado"))

    campos = {f.name for f in Ejemplar._meta.get_fields()}
    ejemplar.codigo = codigo
    ejemplar.titulo_libro = titulo_libro
    ejemplar.autor = autor

    if raw_cantidad.isdigit() and int(raw_cantidad) >= 0:
        nueva_cant = int(raw_cantidad)
        if "cantidad" in campos:
            ejemplar.cantidad = nueva_cant
        elif "ejemplares" in campos:
            ejemplar.ejemplares = nueva_cant
        else:
            cantidades_sesion = request.session.get("ejemplares_cantidad", {})
            cantidades_sesion[str(ejemplar.pk)] = nueva_cant
            request.session["ejemplares_cantidad"] = cantidades_sesion
            request.session.modified = True

        prestados_sesion = request.session.get("prestamos_activos_count", {})
        prestados_actuales = int(prestados_sesion.get(str(ejemplar.pk), 0))
        if nueva_cant - prestados_actuales > 0:
            estado = "Disponible"
        elif nueva_cant == 0:
            estado = "Prestado"

    ejemplar.estado = estado
    ejemplar.save()

    archivo_portada = request.FILES.get("portada_archivo")
    if archivo_portada:
        _guardar_archivo_portada(archivo_portada, codigo, titulo_libro)

    _guardar_categorias(
        ejemplar,
        request.POST.getlist("categorias"),
        request.POST.get("nueva_categoria"),
    )
    return redirect("lista_catalogo")


@login_required
def eliminar_ejemplar(request, pk):
    if not _es_admin(request.user):
        return redirect(_url_catalogo(error="sin_permiso"))
    if request.method == "POST":
        ejemplar = get_object_or_404(Ejemplar, pk=pk)
        CategoriaLibro.objects.filter(ejemplar=ejemplar).delete()
        ejemplar.delete()
    return redirect("lista_catalogo")


@login_required
def prestar_ejemplar(request, pk):
    estado_usuario = _procesar_vencimientos_y_recordatorios(request, request.user)
    ejemplar = get_object_or_404(Ejemplar, pk=pk)
    seccion_origen = (request.POST.get("seccion_origen") or request.GET.get("seccion") or "catalogo").strip()
    if seccion_origen not in ("catalogo", "categorias", "prestamos"):
        seccion_origen = "catalogo"

    categoria_origen = (request.POST.get("categoria_origen") or request.GET.get("categoria") or "").strip()
    detalle_origen = (request.POST.get("detalle_origen") or str(ejemplar.pk)).strip()

    if request.method != "POST":
        return redirect(
            _url_catalogo(
                seccion=seccion_origen,
                categoria=categoria_origen,
                detalle=detalle_origen,
                abrir_prestamo="1",
            )
        )

    if estado_usuario["penalizacion_activa"]:
        return redirect(
            _url_catalogo(
                seccion=seccion_origen,
                categoria=categoria_origen,
                detalle=detalle_origen,
                error="usuario_penalizado",
            )
        )

    if estado_usuario["tiene_vencido_sin_devolver"]:
        return redirect(
            _url_catalogo(
                seccion=seccion_origen,
                categoria=categoria_origen,
                detalle=detalle_origen,
                error="prestamo_vencido_pendiente",
            )
        )

    prestados_sesion = request.session.get("prestamos_activos_count", {})
    info = _info_ejemplar(request, ejemplar, prestados_sesion, estado_usuario=estado_usuario)

    if info["es_dueno_actual"]:
        return redirect(
            _url_catalogo(
                seccion=seccion_origen,
                categoria=categoria_origen,
                detalle=detalle_origen,
                error="ya_prestado_por_ti",
            )
        )

    if _contar_prestamos_activos_usuario(request, request.user) >= MAX_PRESTAMOS_POR_USUARIO:
        return redirect(
            _url_catalogo(
                seccion=seccion_origen,
                categoria=categoria_origen,
                detalle=detalle_origen,
                error="limite_3_prestamos",
            )
        )

    if info["disponibles"] <= 0:
        return redirect(
            _url_catalogo(
                seccion=seccion_origen,
                categoria=categoria_origen,
                detalle=detalle_origen,
                error="sin_ejemplares",
            )
        )

    raw_inicio = (request.POST.get("fecha_prestamo") or "").strip()
    raw_devolucion = (request.POST.get("fecha_devolucion_estimada") or "").strip()
    estado_entrega = (request.POST.get("estado_entrega") or "Buen estado").strip()
    observaciones = (request.POST.get("observaciones") or "").strip()

    try:
        fecha_inicio = date.fromisoformat(raw_inicio) if raw_inicio else timezone.now().date()
        fecha_devolucion = (
            date.fromisoformat(raw_devolucion)
            if raw_devolucion
            else (fecha_inicio + timedelta(days=MAX_DIAS_PRESTAMO))
        )
    except ValueError:
        return redirect(
            _url_catalogo(
                seccion=seccion_origen,
                categoria=categoria_origen,
                detalle=detalle_origen,
                abrir_prestamo="1",
                error="fecha_invalida",
            )
        )

    dias = (fecha_devolucion - fecha_inicio).days
    if dias < 1 or dias > MAX_DIAS_PRESTAMO:
        return redirect(
            _url_catalogo(
                seccion=seccion_origen,
                categoria=categoria_origen,
                detalle=detalle_origen,
                abrir_prestamo="1",
                error="rango_5_dias",
            )
        )

    key = str(ejemplar.pk)
    nuevo_prestados = info["prestados_actuales"] + 1
    prestados_sesion[key] = nuevo_prestados
    request.session["prestamos_activos_count"] = prestados_sesion

    if nuevo_prestados >= info["total_copias"]:
        ejemplar.estado = "Prestado"
        ejemplar.save()

    _registrar_prestamo(
        ejemplar,
        request.user,
        fecha_prestamo=fecha_inicio,
        fecha_devolucion_est=fecha_devolucion,
        estado_entrega=estado_entrega,
        observaciones=observaciones,
    )

    prestamos_por_usuario = request.session.get("prestamos_por_usuario", {})
    usuarios_key = [int(x) for x in prestamos_por_usuario.get(key, []) if str(x).isdigit()]
    if request.user.pk not in usuarios_key:
        usuarios_key.append(request.user.pk)
    prestamos_por_usuario[key] = usuarios_key
    request.session["prestamos_por_usuario"] = prestamos_por_usuario

    detalles_sesion = request.session.get("prestamos_detalles", {})
    detalles_sesion[f"{key}:{request.user.pk}"] = {
        "fecha_prestamo": fecha_inicio.strftime("%d/%m/%Y"),
        "fecha_devolucion": fecha_devolucion.strftime("%d/%m/%Y"),
        "fecha_devolucion_iso": fecha_devolucion.isoformat(),
        "dias": dias,
        "estado_entrega": estado_entrega,
        "observaciones": observaciones,
    }
    request.session["prestamos_detalles"] = detalles_sesion
    request.session.modified = True

    return redirect(
        _url_catalogo(
            seccion=seccion_origen,
            categoria=categoria_origen,
            detalle=detalle_origen,
        )
    )


@login_required
def devolver_ejemplar(request, pk):
    seccion_origen = (request.POST.get("seccion_origen") or request.GET.get("seccion") or "catalogo").strip()
    if seccion_origen not in ("catalogo", "categorias", "prestamos"):
        seccion_origen = "catalogo"
    categoria_origen = (request.POST.get("categoria_origen") or request.GET.get("categoria") or "").strip()

    if request.method == "POST":
        ejemplar = get_object_or_404(Ejemplar, pk=pk)
        estado_devolucion = (request.POST.get("estado_devolucion") or "Bueno").strip()
        if estado_devolucion not in ("Bueno", "Malo"):
            estado_devolucion = "Bueno"
        nota_devolucion = (request.POST.get("nota_devolucion") or "").strip()

        permitido, motivo = _dueno_prestamo_y_marcar_devuelto(
            request,
            ejemplar,
            estado_devolucion=estado_devolucion,
            nota_devolucion=nota_devolucion,
        )
        if not permitido:
            return redirect(_url_catalogo(seccion=seccion_origen, categoria=categoria_origen, error=motivo))

        prestados_sesion = request.session.get("prestamos_activos_count", {})
        key = str(ejemplar.pk)
        actuales = max(int(prestados_sesion.get(key, 1)) - 1, 0)
        if actuales == 0:
            prestados_sesion.pop(key, None)
        else:
            prestados_sesion[key] = actuales

        ejemplar.estado = "Disponible"
        ejemplar.save()

        request.session["prestamos_activos_count"] = prestados_sesion
        request.session.modified = True
    return redirect(_url_catalogo(seccion=seccion_origen, categoria=categoria_origen))


@login_required
def guardar_usuario(request):
    if not _es_admin(request.user):
        return redirect(_url_catalogo(error="sin_permiso"))
    if request.method != "POST":
        return redirect(_url_catalogo(seccion="usuarios"))

    usuario_id = (request.POST.get("usuario_id") or "").strip()
    username = (request.POST.get("username") or "").strip()
    nombre_completo = (request.POST.get("nombre_completo") or "").strip()
    email = (request.POST.get("email") or "").strip()
    direccion = (request.POST.get("direccion") or "").strip()
    municipio = (request.POST.get("municipio") or "").strip()
    estado = (request.POST.get("estado") or "").strip()
    password = request.POST.get("password") or ""
    rol = request.POST.get("rol") or "activo"
    activo = request.POST.get("is_active") == "on"

    if not username:
        return redirect(_url_catalogo(seccion="usuarios", error="usuario_obligatorio"))

    partes_nombre = nombre_completo.split(" ", 1)
    first_name = partes_nombre[0] if partes_nombre and partes_nombre[0] else ""
    last_name = partes_nombre[1] if len(partes_nombre) > 1 else ""

    if usuario_id.isdigit():
        user_obj = get_object_or_404(User, pk=int(usuario_id))
        if User.objects.filter(username__iexact=username).exclude(pk=user_obj.pk).exists():
            return redirect(
                _url_catalogo(seccion="usuarios", editar_usuario=user_obj.pk, error="usuario_duplicado")
            )
        user_obj.username = username
        user_obj.first_name = first_name
        user_obj.last_name = last_name
        user_obj.email = email
        user_obj.is_active = activo
        user_obj.is_superuser = rol == "superusuario"
        user_obj.is_staff = rol in ("superusuario", "staff")
        if password:
            user_obj.set_password(password)
        user_obj.save()
    else:
        if User.objects.filter(username__iexact=username).exists():
            return redirect(_url_catalogo(seccion="usuarios", error="usuario_duplicado"))
        user_obj = User.objects.create_user(
            username=username,
            email=email,
            password=password if password else User.objects.make_random_password(),
            first_name=first_name,
            last_name=last_name,
        )
        user_obj.is_active = activo
        user_obj.is_superuser = rol == "superusuario"
        user_obj.is_staff = rol in ("superusuario", "staff")
        user_obj.save()

    _guardar_ubicacion_sesion(
        request,
        user_obj.pk,
        direccion=direccion,
        municipio=municipio,
        estado=estado,
    )
    if rol == "activo":
        _sincronizar_alumno(
            user_obj,
            nombre_completo=nombre_completo,
            email=email,
            direccion=direccion,
            municipio=municipio,
            estado=estado,
        )

    return redirect(_url_catalogo(seccion="usuarios"))


@login_required
def gestionar_penalizacion_usuario(request, user_id):
    if not _es_admin(request.user):
        return redirect(_url_catalogo(error="sin_permiso"))
    if request.method != "POST":
        return redirect(_url_catalogo(seccion="usuarios"))

    objetivo = get_object_or_404(User, pk=user_id)
    accion = (request.POST.get("accion") or "aplicar").strip()

    if accion == "quitar":
        _quitar_penalizacion_usuario(request, objetivo.pk)
    else:
        raw_dias = (request.POST.get("dias_penalizacion") or "7").strip()
        dias = int(raw_dias) if raw_dias.isdigit() and int(raw_dias) > 0 else 7
        motivo = (request.POST.get("motivo_penalizacion") or "").strip()
        if not motivo:
            motivo = f"Penalización de {dias} día(s) aplicada por administración."
        _aplicar_penalizacion_usuario(
            request,
            objetivo.pk,
            dias_penalizacion=dias,
            motivo=motivo,
            forzar_duracion=True,
        )

    return redirect(_url_catalogo(seccion="usuarios"))