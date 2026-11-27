import calendar as calendar_module
import csv
import json
import re
import unicodedata
from collections import defaultdict
from io import BytesIO
from datetime import date, timedelta
from decimal import Decimal
from urllib.parse import urlencode

from django.conf import settings
from django.core.paginator import Paginator
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.urls import reverse_lazy
from django.db import IntegrityError, connection, transaction
from django.db.models import Prefetch
from django.db.models import Count, Exists, Max, Min, OuterRef, Q
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin, PermissionRequiredMixin, UserPassesTestMixin
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.debug import sensitive_post_parameters
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from apps.core.models import Empresa, Partner
from apps.core.web_views import InstitutoCreateView, InstitutoListView, InstitutoUpdateView
from apps.matricula.models import FichaInscripcion

from .durations import duration_to_minutes, format_duration, minutes_to_duration
from .forms import (
    AsignaturaForm,
    AulaForm,
    BancoPreguntaForm,
    ClaseEstudianteMovimientoForm,
    CursoForm,
    GrupoEstudianteBulkForm,
    HorarioDistribucionBaseForm,
    HorarioDistribucionItemForm,
    HorarioDistribucionFormSet,
    MateriaForm,
    PeriodoForm,
    HorarioAsignacionBaseForm,
    HorarioAsignacionFormSet,
    HorarioClaseForm,
    MoodleConfiguracionForm,
    CoordinacionPlanificacionForm,
    CoordinacionTemaFormSet,
    ClaseHoraDocenteForm,
    DocenteClasePlanificacionForm,
    PlanificacionDocenteBaseForm,
    PlanificacionDocenteFormSet,
    PlanificacionClaseForm,
    PreguntaForm,
    TemaForm,
    TemarioForm,
)
from .models import (
    Asignatura,
    Aula,
    AulaCurso,
    BancoPregunta,
    Clase,
    ClaseAsistencia,
    ClaseEstudianteMovimiento,
    ClaseHoraDocente,
    Curso,
    CursoPeriodo,
    Dia,
    Horario,
    HorarioAulaCurso,
    HorarioAulaCursoExclusion,
    HorarioClase,
    GrupoEstudiante,
    GrupoEstudianteTraslado,
    HorarioDia,
    Materia,
    MateriaCurso,
    MoodleConfiguracion,
    MoodleCalificacion,
    MoodleCuenta,
    MoodleCurso,
    MoodleMatricula,
    MateriaSubtema,
    MateriaTema,
    Periodo,
    PlanificacionClase,
    PlanificacionDocente,
    PlanificacionTema,
    ProfesorMateriaCurso,
    Pregunta,
    Competencia,
    Estrategia,
    Recurso,
    ClaseRecurso,
    Tema,
    Subtema,
    Temario,
)


def can_view_all_horarios(user):
    return user.is_superuser or user.groups.filter(name="Director").exists() or user.has_perm("academico.view_all_horarioclase")


UNASSIGNED_CLASS_ALERT_DAYS = 30
CLASS_ASSIGNMENT_LOCK_STATES = {"revision", "aprobada"}
CLASS_ASSIGNMENT_LOCK_MESSAGE = "La clase no se puede modificar porque tiene una planificacion enviada o aprobada."


def file_attachment_meta(file_field):
    if not file_field:
        return None
    name = str(file_field.name or "")
    filename = name.rsplit("/", 1)[-1]
    if name.startswith("academico/bolsa_recursos/"):
        filename = re.sub(r"^[0-9a-f]{32}_", "", filename)
    extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    file_types = {
        "pdf": {
            "extensions": {"pdf"},
            "icon": "ri-file-pdf-line",
            "label": "PDF",
        },
        "word": {
            "extensions": {"doc", "docx", "odt"},
            "icon": "ri-file-word-line",
            "label": "Word",
        },
        "excel": {
            "extensions": {"csv", "ods", "xls", "xlsx"},
            "icon": "ri-file-excel-line",
            "label": "Excel",
        },
        "ppt": {
            "extensions": {"odp", "ppt", "pptx"},
            "icon": "ri-file-ppt-line",
            "label": "Presentacion",
        },
        "image": {
            "extensions": {"gif", "jpeg", "jpg", "png", "svg", "webp"},
            "icon": "ri-file-image-line",
            "label": "Imagen",
        },
        "zip": {
            "extensions": {"7z", "gz", "rar", "tar", "zip"},
            "icon": "ri-file-zip-line",
            "label": "Comprimido",
        },
        "video": {
            "extensions": {"avi", "mkv", "mov", "mp4", "webm"},
            "icon": "ri-file-video-line",
            "label": "Video",
        },
        "audio": {
            "extensions": {"m4a", "mp3", "ogg", "wav"},
            "icon": "ri-file-music-line",
            "label": "Audio",
        },
        "text": {
            "extensions": {"md", "rtf", "txt"},
            "icon": "ri-file-text-line",
            "label": "Texto",
        },
    }
    for kind, config in file_types.items():
        if extension in config["extensions"]:
            return {
                "kind": kind,
                "icon": config["icon"],
                "label": config["label"],
                "filename": filename,
            }
    return {
        "kind": "file",
        "icon": "ri-file-line",
        "label": extension.upper() if extension else "Archivo",
        "filename": filename or "Archivo",
    }


def can_assign_docente(user):
    return (
        user.is_superuser
        or user.has_perm("academico.add_profesormateriacurso")
        or user.has_perm("academico.change_profesormateriacurso")
    )


def docente_responsable_filter(docente):
    return Q(docente_override=True, docente=docente) | Q(
        docente_override=False,
        materia_curso__profesor_materia_cursos__partner=docente,
        materia_curso__profesor_materia_cursos__auto_generada_por_clases=False,
    )


def es_docente_activo(user):
    docente = getattr(user, "partner", None)
    return bool(docente and docente.es_docente and docente.activo)


def docente_responsable_search_filter(query):
    return (
        Q(docente_override=True, docente__nombre__icontains=query)
        | Q(docente_override=True, docente__identificacion__icontains=query)
        | Q(
            docente_override=False,
            materia_curso__profesor_materia_cursos__partner__nombre__icontains=query,
            materia_curso__profesor_materia_cursos__auto_generada_por_clases=False,
        )
        | Q(
            docente_override=False,
            materia_curso__profesor_materia_cursos__partner__identificacion__icontains=query,
            materia_curso__profesor_materia_cursos__auto_generada_por_clases=False,
        )
    )


def planning_catalog_queryset(model, materia):
    if not materia:
        return model.objects.none()
    return (
        model.objects.filter(
            Q(materias=materia)
            | Q(clases__materia_curso__materia=materia)
        )
        .distinct()
        .order_by("nombre")
    )


def get_or_create_planning_catalog_item(model, materia, name):
    item = model.objects.filter(nombre__iexact=name).order_by("pk").first()
    if item is None:
        item = model.objects.create(nombre=name)
    item.materias.add(materia)
    return item


def get_clase_docentes(clase):
    if clase.docente_override:
        return [clase.docente] if clase.docente_id else []
    return [
        item.partner
        for item in clase.materia_curso.profesor_materia_cursos.all()
        if not item.auto_generada_por_clases
    ]


def apellidos_nombres(partner):
    return " ".join(
        part.strip()
        for part in [partner.apellido or "", partner.nombre or ""]
        if part and part.strip()
    )


def texto_orden(value):
    normalized = unicodedata.normalize("NFKD", str(value or "").casefold())
    return "".join(character for character in normalized if not unicodedata.combining(character))


def clase_tiene_docente(clase):
    if clase.docente_override:
        return bool(clase.docente_id)
    return clase.materia_curso.profesor_materia_cursos.filter(auto_generada_por_clases=False).exists()


def planificacion_tema_nombre(profesor_materia_curso, tema):
    materia_curso = profesor_materia_curso.materia_curso
    return f"{materia_curso.grupo} - {materia_curso.materia} - {tema.nombre}"


def ensure_planificacion_docente_for_materia_curso(materia_curso):
    nombre = f"{materia_curso.grupo} - {materia_curso.materia}"
    planificacion, _ = PlanificacionDocente.objects.get_or_create(
        materia_curso=materia_curso,
        defaults={"nombre": nombre},
    )
    if planificacion.nombre != nombre:
        planificacion.nombre = nombre
        planificacion.save(update_fields=["nombre", "updated_at"])
    return planificacion


def sync_planificaciones_tema_for_profesor(profesor_materia_curso):
    temas = Tema.objects.filter(
        planificacion__materia_curso=profesor_materia_curso.materia_curso
    ).order_by("orden", "nombre")
    for tema in temas:
        nombre = planificacion_tema_nombre(profesor_materia_curso, tema)
        planificacion, created = PlanificacionTema.objects.get_or_create(
            profesor_materia_curso=profesor_materia_curso,
            tema=tema,
            defaults={"nombre": nombre},
        )
        if not created and planificacion.nombre != nombre:
            planificacion.nombre = nombre
            planificacion.save(update_fields=["nombre", "updated_at"])


def sync_planificaciones_tema_for_materia_curso(materia_curso):
    for profesor_materia_curso in ProfesorMateriaCurso.objects.select_related(
        "materia_curso__grupo",
        "materia_curso__materia",
    ).filter(materia_curso=materia_curso):
        sync_planificaciones_tema_for_profesor(profesor_materia_curso)


def ensure_planificaciones_tema_for_docente_materia_curso(docente, materia_curso):
    if not docente or not materia_curso:
        return None
    if MateriaTema.objects.filter(materia=materia_curso.materia).exists():
        sync_materia_temas_to_materia_curso(materia_curso)
    profesor_materia_curso, _ = ProfesorMateriaCurso.objects.get_or_create(
        partner=docente,
        materia_curso=materia_curso,
        defaults={"auto_generada_por_clases": True},
    )
    sync_planificaciones_tema_for_profesor(profesor_materia_curso)
    return profesor_materia_curso


def cleanup_auto_planificaciones_tema_for_docente_materia_curso(docente, materia_curso):
    if not docente or not materia_curso:
        return
    if Clase.objects.filter(
        materia_curso=materia_curso,
        docente_override=True,
        docente=docente,
    ).exists():
        return
    ProfesorMateriaCurso.objects.filter(
        partner=docente,
        materia_curso=materia_curso,
        auto_generada_por_clases=True,
    ).delete()


def locked_inherited_classes_queryset(materia_curso):
    return Clase.objects.filter(
        materia_curso=materia_curso,
        docente_override=False,
        estado_planificacion__in=CLASS_ASSIGNMENT_LOCK_STATES,
    )


def real_docente_assignments_queryset(materia_curso):
    return (
        ProfesorMateriaCurso.objects.select_related("partner")
        .filter(materia_curso=materia_curso, auto_generada_por_clases=False)
    )


def preserved_inherited_classes_queryset(materia_curso, preserve_before_date=None):
    filters = Q(estado_planificacion__in=CLASS_ASSIGNMENT_LOCK_STATES)
    if preserve_before_date:
        filters |= Q(fecha__lt=preserve_before_date)
    return Clase.objects.filter(
        materia_curso=materia_curso,
        docente_override=False,
    ).filter(filters)


def assign_real_docente_to_materia_curso(materia_curso, docente, preserve_before_date=None):
    real_assignments = list(
        real_docente_assignments_queryset(materia_curso)
        .select_for_update()
        .order_by("partner__nombre", "pk")
    )
    replaced_assignments = [item for item in real_assignments if item.partner_id != docente.pk]
    preserved_class_ids = list(
        preserved_inherited_classes_queryset(materia_curso, preserve_before_date)
        .select_for_update()
        .values_list("pk", flat=True)
    )
    if preserved_class_ids and len(replaced_assignments) > 1:
        return {
            "ok": False,
            "message": (
                "No se puede reemplazar el docente porque hay clases enviadas, aprobadas "
                "o anteriores y la materia tiene varios docentes asignados."
            ),
        }
    if preserved_class_ids and replaced_assignments:
        previous_assignment = replaced_assignments[0]
        Clase.objects.filter(pk__in=preserved_class_ids).update(
            docente=previous_assignment.partner,
            docente_override=True,
        )
        previous_assignment.auto_generada_por_clases = True
        previous_assignment.save(update_fields=["auto_generada_por_clases"])
        sync_planificaciones_tema_for_profesor(previous_assignment)
    elif preserved_class_ids and not real_assignments:
        Clase.objects.filter(pk__in=preserved_class_ids).update(
            docente=None,
            docente_override=True,
        )

    ProfesorMateriaCurso.objects.filter(
        materia_curso=materia_curso,
        auto_generada_por_clases=False,
    ).exclude(partner=docente).delete()
    profesor_materia_curso, _ = ProfesorMateriaCurso.objects.get_or_create(
        partner=docente,
        materia_curso=materia_curso,
    )
    if profesor_materia_curso.auto_generada_por_clases:
        profesor_materia_curso.auto_generada_por_clases = False
        profesor_materia_curso.save(update_fields=["auto_generada_por_clases"])
    sync_planificaciones_tema_for_profesor(profesor_materia_curso)
    return {
        "ok": True,
        "preserved_count": len(preserved_class_ids),
        "replaced": bool(replaced_assignments),
        "profesor_materia_curso": profesor_materia_curso,
    }


def remove_real_docentes_from_materia_curso(materia_curso):
    real_assignments = list(
        real_docente_assignments_queryset(materia_curso)
        .select_for_update()
        .order_by("partner__nombre", "pk")
    )
    locked_class_ids = list(
        locked_inherited_classes_queryset(materia_curso)
        .select_for_update()
        .values_list("pk", flat=True)
    )
    if locked_class_ids and real_assignments:
        return {
            "ok": False,
            "message": "No se puede quitar el docente porque hay clases con planificacion enviada o aprobada.",
        }
    ProfesorMateriaCurso.objects.filter(
        materia_curso=materia_curso,
        auto_generada_por_clases=False,
    ).delete()
    return {"ok": True, "removed_count": len(real_assignments)}


def sync_materia_temas_to_materia_curso(materia_curso):
    materia_temas = list(
        MateriaTema.objects.filter(materia=materia_curso.materia)
        .prefetch_related("subtemas_base")
        .order_by("orden", "nombre")
    )
    if not materia_temas:
        planificacion = PlanificacionDocente.objects.filter(materia_curso=materia_curso).first()
        if planificacion:
            planificacion.temas_planificacion.all().delete()
            sync_planificaciones_tema_for_materia_curso(materia_curso)
            return planificacion
        return None
    planificacion = ensure_planificacion_docente_for_materia_curso(materia_curso)
    kept_tema_ids = set()
    for order, materia_tema in enumerate(materia_temas, start=1):
        tema = planificacion.temas_planificacion.filter(materia_tema=materia_tema).first()
        if tema is None:
            tema = planificacion.temas_planificacion.filter(
                materia_tema__isnull=True,
                nombre__iexact=materia_tema.nombre,
            ).first()
        if tema is None:
            tema = Tema(planificacion=planificacion)
        tema.materia_tema = materia_tema
        tema.nombre = materia_tema.nombre
        tema.detalle = materia_tema.detalle
        tema.orden = order
        tema.save()
        kept_tema_ids.add(tema.pk)

        kept_subtema_ids = set()
        subtemas_base = materia_tema.subtemas_base.order_by("orden", "nombre")
        for subtema_order, materia_subtema in enumerate(subtemas_base, start=1):
            subtema = tema.subtemas_planificacion.filter(materia_subtema=materia_subtema).first()
            if subtema is None:
                subtema = tema.subtemas_planificacion.filter(
                    materia_subtema__isnull=True,
                    nombre__iexact=materia_subtema.nombre,
                ).first()
            if subtema is None:
                subtema = Subtema(tema=tema)
            subtema.materia_subtema = materia_subtema
            subtema.nombre = materia_subtema.nombre
            subtema.descripcion = materia_subtema.descripcion
            subtema.orden = subtema_order
            subtema.save()
            kept_subtema_ids.add(subtema.pk)
        tema.subtemas_planificacion.exclude(pk__in=kept_subtema_ids).delete()
    planificacion.temas_planificacion.exclude(pk__in=kept_tema_ids).delete()
    sync_planificaciones_tema_for_materia_curso(materia_curso)
    return planificacion


def sync_planificaciones_tema_for_docente(docente):
    for profesor_materia_curso in ProfesorMateriaCurso.objects.select_related(
        "materia_curso__grupo",
        "materia_curso__materia",
    ).filter(partner=docente):
        sync_planificaciones_tema_for_profesor(profesor_materia_curso)


def clase_subtema_ids(clases, tema=None, exclude_clase=None):
    ids = set()
    for clase in clases:
        if exclude_clase and clase.pk == exclude_clase.pk:
            continue
        if tema and not clase.has_tema_planificado(tema):
            continue
        for subtema in clase.get_subtemas_planificados():
            if not tema or subtema.tema_id == tema.pk:
                ids.add(subtema.pk)
    return ids


def planning_percent(done, total):
    return round((done / total) * 100) if total else 0


def topic_temario_progress(materia_curso, tema, docente=None):
    if not tema:
        return {"progress": 0, "covered": 0, "total": 0}
    subtema_ids = set(tema.subtemas_planificacion.values_list("id", flat=True))
    if not subtema_ids:
        return {"progress": 0, "covered": 0, "total": 0}
    clases = (
        Clase.objects.select_related("tema", "subtema")
        .prefetch_related("clase_temas__tema", "clase_subtemas__subtema")
        .filter(materia_curso=materia_curso)
        .filter(Q(tema=tema) | Q(temas=tema))
    )
    if docente:
        clases = clases.filter(docente_responsable_filter(docente))
    covered = len(clase_subtema_ids(list(clases.distinct()), tema) & subtema_ids)
    total = len(subtema_ids)
    return {
        "progress": planning_percent(covered, total),
        "covered": covered,
        "total": total,
    }


def materia_temario_progress(materia_curso, docente=None):
    temas = Tema.objects.filter(planificacion__materia_curso=materia_curso)
    subtema_ids = set(Subtema.objects.filter(tema__in=temas).values_list("id", flat=True))
    if not subtema_ids:
        return {"progress": 0, "covered": 0, "total": 0}
    clases = (
        Clase.objects.select_related("tema", "subtema")
        .prefetch_related("clase_temas__tema", "clase_subtemas__subtema")
        .filter(materia_curso=materia_curso)
        .filter(Q(tema__in=temas) | Q(temas__in=temas))
    )
    if docente:
        clases = clases.filter(docente_responsable_filter(docente))
    covered = len(clase_subtema_ids(list(clases.distinct())) & subtema_ids)
    total = len(subtema_ids)
    return {
        "progress": planning_percent(covered, total),
        "covered": covered,
        "total": total,
    }


def clases_sin_docente_queryset(curso=None, start_date=None, end_date=None):
    real_docentes = ProfesorMateriaCurso.objects.filter(
        materia_curso=OuterRef("materia_curso"),
        auto_generada_por_clases=False,
    )
    queryset = (
        Clase.objects.select_related(
            "materia_curso__materia",
            "materia_curso__grupo",
            "docente",
            "horario_aula_curso__aula_curso__aula",
            "horario_aula_curso__horario_dia__horario",
        )
        .annotate(has_real_docente=Exists(real_docentes))
        .filter(
            Q(docente_override=True, docente__isnull=True)
            | Q(docente_override=False, has_real_docente=False)
        )
        .distinct()
    )
    if curso:
        queryset = queryset.filter(materia_curso__grupo=curso)
    if start_date:
        queryset = queryset.filter(fecha__gte=start_date)
    if end_date:
        queryset = queryset.filter(fecha__lte=end_date)
    return queryset.order_by("fecha", "horario_aula_curso__horario_dia__horario__hora_inicio")


def clases_sin_docente_alert(curso=None, days=UNASSIGNED_CLASS_ALERT_DAYS, limit=6, include_items=True):
    today = timezone.localdate()
    queryset = clases_sin_docente_queryset(
        curso=curso,
        start_date=today,
        end_date=today + timedelta(days=days),
    )
    assign_url = reverse_lazy("academico:planificacion_academica")
    if curso:
        assign_url = f"{assign_url}?{urlencode({'curso': curso.pk})}"
    return {
        "count": queryset.count(),
        "items": list(queryset[:limit]) if include_items else [],
        "days": days,
        "assign_url": assign_url,
    }


class CoordinacionRequiredMixin(LoginRequiredMixin):
    permission_required = None
    permission_required_any = ()

    def dispatch(self, request, *args, **kwargs):
        permissions = self.permission_required
        if isinstance(permissions, str):
            has_permission = request.user.has_perm(permissions)
        else:
            has_permission = bool(permissions) and request.user.has_perms(permissions)
        if self.permission_required_any:
            has_permission = has_permission or any(
                request.user.has_perm(permission) for permission in self.permission_required_any
            )
        if not has_permission:
            return self.handle_no_permission()
        return super().dispatch(request, *args, **kwargs)


class DireccionRequiredMixin(CoordinacionRequiredMixin):
    pass


def readable_text_color(hex_color):
    color = (hex_color or "").lstrip("#")
    if len(color) != 6:
        return "#ffffff"
    try:
        red = int(color[0:2], 16)
        green = int(color[2:4], 16)
        blue = int(color[4:6], 16)
    except ValueError:
        return "#ffffff"
    brightness = (red * 299 + green * 587 + blue * 114) / 1000
    return "#111827" if brightness > 160 else "#ffffff"


def xlsx_color(hex_color):
    return (hex_color or "#2563eb").replace("#", "").upper()


SCHEDULE_EXPORT_COLUMN_WIDTH = 30
SCHEDULE_EXPORT_LINE_HEIGHT = 15
SCHEDULE_EXPORT_MIN_ROW_HEIGHT = 78
SCHEDULE_EXPORT_MAX_ROW_HEIGHT = 360


def estimated_schedule_wrapped_lines(value, column_width=SCHEDULE_EXPORT_COLUMN_WIDTH):
    line_count = 0
    wrap_width = max(1, column_width - 4)
    for line in str(value).splitlines() or [""]:
        line_count += max(1, (len(line) + wrap_width - 1) // wrap_width)
    return line_count


def schedule_export_row_height(line_count):
    calculated = line_count * SCHEDULE_EXPORT_LINE_HEIGHT + 10
    return max(SCHEDULE_EXPORT_MIN_ROW_HEIGHT, min(SCHEDULE_EXPORT_MAX_ROW_HEIGHT, calculated))


def safe_sheet_title(title):
    invalid = '[]:*?/\\'
    cleaned = "".join("_" if char in invalid else char for char in str(title or "Hoja"))
    return cleaned[:31] or "Hoja"


class CursoListView(InstitutoListView):
    model = Curso
    template_name = "academico/curso_list.html"
    title = "Cursos"
    create_url_name = "academico:curso_nuevo"
    update_url_name = "academico:curso_editar"
    columns = (
        ("Nombre", "nombre"),
        ("Activo", "activo"),
        ("Descripcion", "descripcion"),
    )

    def get_queryset(self):
        queryset = super().get_queryset()
        q = self.request.GET.get("q")
        if q:
            queryset = queryset.filter(Q(nombre__icontains=q) | Q(descripcion__icontains=q))
        return queryset


class CursoCreateView(InstitutoCreateView):
    model = Curso
    form_class = CursoForm
    template_name = "academico/curso_form.html"
    title = "Nuevo curso"
    success_url = reverse_lazy("academico:curso_list")
    cancel_url = reverse_lazy("academico:curso_list")

    def dispatch(self, request, *args, **kwargs):
        today = timezone.localdate()
        if not Periodo.objects.filter(fecha_fin__gte=today).exists():
            return render(
                request,
                "academico/curso_sin_periodo.html",
                {
                    "title": "Nuevo curso",
                    "periodo_create_url": reverse_lazy("academico:periodo_nuevo"),
                    "cancel_url": reverse_lazy("academico:curso_list"),
                },
            )
        return super().dispatch(request, *args, **kwargs)


class CursoUpdateView(InstitutoUpdateView):
    model = Curso
    form_class = CursoForm
    template_name = "academico/curso_form.html"
    title = "Editar curso"
    success_url = reverse_lazy("academico:curso_list")
    cancel_url = reverse_lazy("academico:curso_list")


class CursoToggleActivoView(LoginRequiredMixin, PermissionRequiredMixin, View):
    permission_required = "academico.change_curso"

    def post(self, request, pk):
        curso = get_object_or_404(Curso, pk=pk)
        curso.activo = not curso.activo
        curso.usuario_updated = request.user
        curso.save(update_fields=["activo", "updated_at", "usuario_updated"])
        estado = "activado" if curso.activo else "desactivado"
        messages.success(request, f"Curso {estado} correctamente.")
        return redirect("academico:curso_list")


class AulaListView(InstitutoListView):
    model = Aula
    template_name = "academico/aula_list.html"
    title = "Aulas"
    create_url_name = "academico:aula_nueva"
    update_url_name = "academico:aula_editar"
    columns = (
        ("Nombre", "nombre"),
        ("Descripcion", "descripcion"),
    )

    def get_queryset(self):
        queryset = super().get_queryset()
        q = self.request.GET.get("q")
        if q:
            queryset = queryset.filter(Q(nombre__icontains=q) | Q(descripcion__icontains=q))
        return queryset


class AulaCreateView(InstitutoCreateView):
    model = Aula
    form_class = AulaForm
    template_name = "academico/aula_form.html"
    title = "Nueva aula"
    success_url = reverse_lazy("academico:aula_list")
    cancel_url = reverse_lazy("academico:aula_list")


class AulaUpdateView(InstitutoUpdateView):
    model = Aula
    form_class = AulaForm
    template_name = "academico/aula_form.html"
    title = "Editar aula"
    success_url = reverse_lazy("academico:aula_list")
    cancel_url = reverse_lazy("academico:aula_list")


class MateriaListView(InstitutoListView):
    model = Materia
    template_name = "academico/materia_list.html"
    title = "Materias"
    create_url_name = "academico:materia_nueva"
    update_url_name = "academico:materia_editar"
    columns = (
        ("Nombre", "nombre"),
        ("Nombre corto", "nombre_corto"),
        ("Color", "color"),
        ("Descripcion", "descripcion"),
    )

    def get_queryset(self):
        queryset = super().get_queryset()
        q = self.request.GET.get("q")
        if q:
            queryset = queryset.filter(
                Q(nombre__icontains=q)
                | Q(nombre_corto__icontains=q)
                | Q(descripcion__icontains=q)
            )
        return queryset


class MateriaCreateView(InstitutoCreateView):
    model = Materia
    form_class = MateriaForm
    template_name = "academico/materia_form.html"
    title = "Nueva materia"
    success_url = reverse_lazy("academico:materia_list")
    cancel_url = reverse_lazy("academico:materia_list")


class MateriaUpdateView(InstitutoUpdateView):
    model = Materia
    form_class = MateriaForm
    template_name = "academico/materia_form.html"
    title = "Editar materia"
    success_url = reverse_lazy("academico:materia_list")
    cancel_url = reverse_lazy("academico:materia_list")


class PeriodoListView(InstitutoListView):
    model = Periodo
    template_name = "academico/periodo_list.html"
    title = "Periodos"
    create_url_name = "academico:periodo_nuevo"
    update_url_name = "academico:periodo_editar"
    columns = (
        ("Nombre", "nombre"),
        ("Inicio", "fecha_inicio"),
        ("Fin", "fecha_fin"),
    )

    def get_queryset(self):
        queryset = super().get_queryset()
        q = self.request.GET.get("q")
        if q:
            queryset = queryset.filter(Q(nombre__icontains=q))
        return queryset


class PeriodoCreateView(InstitutoCreateView):
    model = Periodo
    form_class = PeriodoForm
    template_name = "academico/periodo_form.html"
    title = "Nuevo periodo"
    success_url = reverse_lazy("academico:periodo_list")
    cancel_url = reverse_lazy("academico:periodo_list")


class PeriodoUpdateView(InstitutoUpdateView):
    model = Periodo
    form_class = PeriodoForm
    template_name = "academico/periodo_form.html"
    title = "Editar periodo"
    success_url = reverse_lazy("academico:periodo_list")
    cancel_url = reverse_lazy("academico:periodo_list")

    def post(self, request, *args, **kwargs):
        if self.get_object().estado == "cerrado":
            messages.error(request, "Un periodo cerrado no se puede modificar.")
            return redirect("academico:periodo_list")
        return super().post(request, *args, **kwargs)


class PeriodoCloseView(LoginRequiredMixin, PermissionRequiredMixin, View):
    permission_required = "academico.close_periodo"

    def post(self, request, pk):
        with transaction.atomic():
            periodo = get_object_or_404(Periodo.objects.select_for_update(), pk=pk)
            if periodo.estado == "cerrado":
                messages.info(request, "El periodo ya estaba cerrado.")
                return redirect("academico:periodo_list")

            periodo.estado = "cerrado"
            periodo.save(update_fields=["estado"])
            finalizadas = GrupoEstudiante.objects.filter(
                periodo=periodo,
                estado="activo",
            ).update(
                estado="finalizado",
                fecha_fin=periodo.fecha_fin,
                usuario_updated=request.user,
                updated_at=timezone.now(),
            )

        messages.success(
            request,
            f"Periodo cerrado. Se finalizaron {finalizadas} asignacion(es) y se conservo su historial.",
        )
        return redirect("academico:periodo_list")


class HorarioDistribucionListView(LoginRequiredMixin, PermissionRequiredMixin, View):
    permission_required = "academico.view_horarioaulacurso"
    template_name = "academico/horario_distribucion_list.html"

    def get(self, request, *args, **kwargs):
        q = request.GET.get("q")
        grupos = (
            Curso.objects.filter(aula_cursos__horario_aula_cursos__fecha__isnull=True)
            .annotate(total_horarios=Count("aula_cursos__horario_aula_cursos", distinct=True))
            .order_by("nombre")
            .distinct()
        )
        if q:
            grupos = grupos.filter(nombre__icontains=q)

        return render(
            request,
            self.template_name,
            {
                "title": "Horarios",
                "grupos": grupos,
                "can_edit": request.user.has_perm("academico.change_horarioaulacurso"),
                "create_url_name": "academico:horario_distribucion_nuevo"
                if request.user.has_perm("academico.add_horarioaulacurso")
                else "",
            },
        )


class HorarioDistribucionDetalleView(LoginRequiredMixin, PermissionRequiredMixin, View):
    permission_required = "academico.view_horarioaulacurso"
    template_name = "academico/horario_distribucion_detalle.html"

    def get(self, request, curso_pk):
        curso = get_object_or_404(Curso, pk=curso_pk)
        horarios = (
            HorarioAulaCurso.objects.select_related(
                "aula_curso__curso",
                "aula_curso__aula",
                "horario_dia__dia",
                "horario_dia__horario",
            )
            .order_by(
                "aula_curso__curso__nombre",
                "horario_dia__dia__id",
                "horario_dia__horario__hora_inicio",
                "aula_curso__aula__nombre",
            )
            .filter(aula_curso__curso=curso)
            .filter(fecha__isnull=True)
        )
        return render(
            request,
            self.template_name,
            {
                "title": "Detalle de horario",
                "curso": curso,
                "horarios": horarios,
                "can_edit": request.user.has_perm("academico.change_horarioaulacurso"),
            },
        )


def _active_periods_by_curso_ids(curso_ids):
    periods_by_curso = defaultdict(list)
    if not curso_ids:
        return periods_by_curso
    for cp in CursoPeriodo.objects.select_related("periodo").filter(curso_id__in=curso_ids):
        periods_by_curso[cp.curso_id].append(cp.periodo)
    return periods_by_curso


def _schedule_candidate_active_ranges(candidate, periods_by_curso):
    """Return active (fecha_inicio, fecha_fin) ranges for a recurring schedule, or None if unperiodized."""
    periods = periods_by_curso.get(candidate.aula_curso.curso_id, [])
    if not periods:
        return None
    return [
        (p.fecha_inicio, p.fecha_fin)
        for p in periods
        if p.estado != "cerrado"
    ]


def _recurring_schedule_conflicts_on_dates(candidate, target_dates, periods_by_curso):
    active_ranges = _schedule_candidate_active_ranges(candidate, periods_by_curso)
    if active_ranges is not None and not active_ranges:
        return False
    if active_ranges is not None:
        dates_to_check = [
            d for d in target_dates
            if any(start <= d <= end for start, end in active_ranges)
        ]
    else:
        dates_to_check = list(target_dates)
    if not dates_to_check:
        return False
    excluded_dates = set(
        candidate.exclusiones.filter(fecha__in=dates_to_check).values_list("fecha", flat=True)
    )
    return any(d not in excluded_dates for d in dates_to_check)


def _periods_overlap(ranges_a, ranges_b):
    if ranges_a is None or ranges_b is None:
        return True
    if not ranges_a or not ranges_b:
        return False
    return any(
        start_a <= end_b and end_a >= start_b
        for start_a, end_a in ranges_a
        for start_b, end_b in ranges_b
    )


class HorarioDistribucionCreateView(LoginRequiredMixin, PermissionRequiredMixin, View):
    permission_required = "academico.add_horarioaulacurso"
    template_name = "academico/horario_distribucion_form.html"
    replace_existing = False

    def get(self, request, *args, **kwargs):
        curso = self.get_curso()
        base_initial = {"curso": curso.pk} if curso else None
        base_form = HorarioDistribucionBaseForm(initial=base_initial)
        formset = self.get_formset(curso=curso)
        return render(request, self.template_name, self.get_context(base_form, formset))

    def post(self, request, *args, **kwargs):
        base_form = HorarioDistribucionBaseForm(request.POST)
        formset = HorarioDistribucionFormSet(request.POST)
        if base_form.is_valid() and formset.is_valid():
            curso = base_form.cleaned_data["curso"]
            schedule_rows = [(form, form.cleaned_data) for form in formset if form.has_schedule_data()]
            if not schedule_rows:
                base_form.add_error(None, "Agrega al menos un horario.")
                return render(request, self.template_name, self.get_context(base_form, formset))
            if self.has_schedule_conflicts(curso, schedule_rows):
                return render(request, self.template_name, self.get_context(base_form, formset))

            saved = 0
            duplicates = 0
            with transaction.atomic():
                if self.replace_existing:
                    HorarioAulaCurso.objects.filter(aula_curso__curso=curso, fecha__isnull=True).delete()
                for _, row in schedule_rows:
                    aula = row["aula"]
                    dia = row["dia"]
                    hora_inicio = row["hora_inicio"]
                    hora_fin = row["hora_fin"]

                    aula_curso, _ = AulaCurso.objects.get_or_create(
                        aula=aula,
                        curso=curso,
                        defaults={"nombre": f"{aula} - {curso}"},
                    )
                    horario, _ = Horario.objects.get_or_create(
                        hora_inicio=hora_inicio,
                        hora_fin=hora_fin,
                    )
                    horario_dia, _ = HorarioDia.objects.get_or_create(
                        dia=dia,
                        horario=horario,
                    )
                    _, created = HorarioAulaCurso.objects.get_or_create(
                        aula_curso=aula_curso,
                        horario_dia=horario_dia,
                        fecha=None,
                    )
                    if created:
                        saved += 1
                    else:
                        duplicates += 1

            if saved:
                message = f"{saved} horario(s) asignado(s)."
                if duplicates:
                    message += f" {duplicates} ya existian."
                messages.success(request, message)
                return redirect(f"{reverse_lazy('academico:horario_distribucion')}?curso={curso.pk}")
            if duplicates:
                messages.info(request, f"{duplicates} horario(s) ya estaban asignados.")
                return redirect(f"{reverse_lazy('academico:horario_distribucion')}?curso={curso.pk}")
        return render(request, self.template_name, self.get_context(base_form, formset))

    def has_schedule_conflicts(self, curso, schedule_rows):
        has_conflicts = False
        seen = {}
        for form, row in schedule_rows:
            aula = row["aula"]
            dia = row["dia"]
            hora_inicio = row["hora_inicio"]
            hora_fin = row["hora_fin"]
            key = (aula.pk, dia.pk, hora_inicio, hora_fin)
            if key in seen:
                form.add_error("hora_inicio", f"Este horario esta repetido para {aula} el dia {dia}.")
                has_conflicts = True
                continue
            seen[key] = True

            candidates = list(
                HorarioAulaCurso.objects.select_related(
                    "aula_curso__curso",
                    "horario_dia__horario",
                )
                .filter(
                    aula_curso__aula=aula,
                    aula_curso__curso__activo=True,
                    fecha__isnull=True,
                    horario_dia__dia=dia,
                    horario_dia__horario__hora_inicio__lt=hora_fin,
                    horario_dia__horario__hora_fin__gt=hora_inicio,
                )
                .exclude(aula_curso__curso=curso)
            )
            curso_ids = {curso.pk, *(c.aula_curso.curso_id for c in candidates)}
            periods_by_curso = _active_periods_by_curso_ids(curso_ids)
            current_periods = periods_by_curso.get(curso.pk, [])
            current_ranges = (
                [(p.fecha_inicio, p.fecha_fin) for p in current_periods if p.estado != "cerrado"]
                if current_periods
                else None
            )
            conflict = None
            for candidate in candidates:
                cand_ranges = _schedule_candidate_active_ranges(candidate, periods_by_curso)
                if _periods_overlap(current_ranges, cand_ranges):
                    conflict = candidate
                    break
            if conflict:
                horario = conflict.horario_dia.horario
                form.add_error(
                    "hora_inicio",
                    (
                        f"El horario de {hora_inicio:%H:%M} a {hora_fin:%H:%M} "
                        f"ya esta asignado al aula {aula} en el grupo "
                        f"{conflict.aula_curso.curso} de {horario.hora_inicio:%H:%M} "
                        f"a {horario.hora_fin:%H:%M}."
                    ),
                )
                has_conflicts = True
        return has_conflicts

    def get_curso(self):
        curso_pk = self.kwargs.get("curso_pk") or self.request.GET.get("curso")
        if not curso_pk:
            return None
        return get_object_or_404(Curso, pk=curso_pk)

    def get_formset(self, curso=None):
        initial = []
        if curso:
            horarios = (
                HorarioAulaCurso.objects.select_related(
                    "aula_curso__aula",
                    "horario_dia__dia",
                    "horario_dia__horario",
                )
                .filter(aula_curso__curso=curso)
                .filter(fecha__isnull=True)
                .order_by("horario_dia__dia__id", "horario_dia__horario__hora_inicio", "aula_curso__aula__nombre")
            )
            initial = [
                {
                    "aula": horario.aula_curso.aula,
                    "dia": horario.horario_dia.dia,
                    "hora_inicio": horario.horario_dia.horario.hora_inicio,
                    "hora_fin": horario.horario_dia.horario.hora_fin,
                }
                for horario in horarios
            ]
        return HorarioDistribucionFormSet(initial=initial or [{}])

    def get_context(self, base_form, formset):
        return {
            "title": "Nuevo horario",
            "base_form": base_form,
            "formset": formset,
            "cancel_url": reverse_lazy("academico:horario_distribucion"),
            "edit_url_template": "/academico/horario-distribucion/__curso__/editar/",
        }


class HorarioDistribucionUpdateView(HorarioDistribucionCreateView):
    permission_required = "academico.change_horarioaulacurso"
    replace_existing = True

    def get_context(self, base_form, formset):
        context = super().get_context(base_form, formset)
        context["title"] = "Editar horario"
        return context


class PlanificacionAcademicaView(LoginRequiredMixin, PermissionRequiredMixin, View):
    permission_required = "academico.view_clase"
    template_name = "academico/planificacion_academica.html"

    def get(self, request, *args, **kwargs):
        return render(request, self.template_name, self.get_context())

    def post(self, request, *args, **kwargs):
        action = request.POST.get("planning_action") or "assign_class"
        if action == "reset_planning":
            if not request.user.is_superuser:
                return self.handle_no_permission()
            return self.handle_reset_planning(request)
        if action == "add_schedule":
            if not self.can_add_schedule(request.user):
                return self.handle_no_permission()
            return self.handle_add_schedule(request)
        if action == "delete_schedule":
            if not self.can_delete_schedule(request.user):
                return self.handle_no_permission()
            return self.handle_delete_schedule(request)
        if action == "delete_class":
            if not self.can_delete_class(request.user):
                return self.handle_no_permission()
            return self.handle_delete_class(request)
        if action == "delete_schedule_occurrence":
            if not self.can_delete_class(request.user):
                return self.handle_no_permission()
            return self.handle_delete_schedule_occurrence(request)
        if action == "update_schedule":
            if not self.can_add_schedule(request.user):
                return self.handle_no_permission()
            return self.handle_update_schedule(request)
        if action != "assign_class":
            messages.error(request, "Accion de planificacion no valida.")
            curso_id = self.get_request_curso_id(request)
            redirect_url = reverse_lazy("academico:planificacion_academica")
            if curso_id:
                redirect_url = f"{redirect_url}?curso={curso_id}"
            return redirect(redirect_url)
        if not self.can_save_class(request.user):
            return self.handle_no_permission()
        return self.handle_assign_class(request)

    def can_save_class(self, user):
        return user.is_superuser or user.has_perm("academico.add_clase") or user.has_perm("academico.change_clase")

    def handle_reset_planning(self, request):
        curso = self.get_request_curso(request)
        if not curso or request.POST.get("confirm_reset") != "1":
            messages.error(request, "Confirma el borrado definitivo de la planificación seleccionada.")
            return self.redirect_to_planning(curso)
        with transaction.atomic():
            clase = get_object_or_404(
                Clase.objects.select_for_update(),
                pk=request.POST.get("clase") if str(request.POST.get("clase", "")).isdigit() else None,
                horario_aula_curso__aula_curso__curso=curso,
            )
            reset_fields = self.reset_clase_planificacion(clase)
            ClaseHoraDocente.objects.filter(clase=clase).delete()
            clase.save(update_fields=reset_fields)
        messages.success(
            request,
            "Planificación borrada definitivamente. La clase conserva su asignación y vuelve a estar pendiente para el docente.",
        )
        return self.redirect_to_planning(curso)

    def can_add_schedule(self, user):
        return (
            user.is_superuser
            or user.has_perm("academico.add_horarioaulacurso")
            or user.has_perm("academico.change_horarioaulacurso")
        )

    def can_delete_schedule(self, user):
        return user.is_superuser or user.groups.filter(name="Administrador").exists()

    def can_delete_class(self, user):
        return user.is_superuser or user.has_perm("academico.delete_scheduled_clase")

    @staticmethod
    def class_has_been_given(clase):
        return (
            clase.fecha < timezone.localdate()
            or clase.asistencia_cerrada
            or ClaseHoraDocente.objects.filter(clase=clase).exists()
        )

    def _cleanup_empty_schedule_and_aula_curso(self, horario, curso_periodo=None):
        aula_curso = horario.aula_curso
        if horario.pk:
            has_classes = Clase.objects.filter(horario_aula_curso=horario).exists()
            if not has_classes:
                if horario.fecha is not None:
                    horario.delete()
                elif curso_periodo is not None:
                    period_dates = self.period_dates_for_day(
                        curso_periodo.periodo,
                        horario.horario_dia.dia.dia,
                    )
                    if period_dates:
                        excluded = set(
                            horario.exclusiones.filter(fecha__in=period_dates).values_list("fecha", flat=True)
                        )
                        if all(d in excluded for d in period_dates):
                            horario.delete()
        if aula_curso and aula_curso.pk and not HorarioAulaCurso.objects.filter(aula_curso=aula_curso).exists():
            aula_curso.delete()

    def handle_delete_class(self, request):
        curso = self.get_request_curso(request)
        if not curso:
            messages.error(request, "Selecciona un grupo valido para eliminar la clase.")
            return self.redirect_to_planning()
        if request.POST.get("confirm_delete_class") != "1":
            messages.error(request, "Confirma el borrado definitivo de la clase seleccionada.")
            return self.redirect_to_planning(curso)
        with transaction.atomic():
            clase = get_object_or_404(
                Clase.objects.select_for_update().select_related("horario_aula_curso"),
                pk=request.POST.get("clase") if str(request.POST.get("clase", "")).isdigit() else None,
                horario_aula_curso__aula_curso__curso=curso,
            )
            if self.class_has_been_given(clase):
                messages.error(
                    request,
                    "No se puede eliminar una clase que ya fue dictada. Solo se pueden eliminar clases proximas.",
                )
                return self.redirect_to_planning(curso)
            horario_aula_curso = clase.horario_aula_curso
            fecha_clase = clase.fecha
            delete_following = (
                request.POST.get("delete_following_classes") == "on"
                and horario_aula_curso.fecha is None
            )
            deleted_count = 0
            protected_count = 0
            if delete_following:
                curso_periodo = self.get_schedule_period(curso, fecha_clase)
                if not curso_periodo:
                    messages.error(
                        request,
                        "No se encontraron los limites del periodo para eliminar las clases siguientes.",
                    )
                    return self.redirect_to_planning(curso)
                future_classes = list(
                    Clase.objects.select_for_update()
                    .filter(
                        horario_aula_curso=horario_aula_curso,
                        fecha__gte=fecha_clase,
                        fecha__lte=curso_periodo.periodo.fecha_fin,
                    )
                    .order_by("fecha")
                )
                protected_dates = set()
                for future_class in future_classes:
                    if self.class_has_been_given(future_class):
                        protected_dates.add(future_class.fecha)
                        protected_count += 1
                        continue
                    self.delete_clase_assignment(future_class)
                    deleted_count += 1

                recurrence_dates = [
                    item
                    for item in self.period_dates_for_day(
                        curso_periodo.periodo,
                        horario_aula_curso.horario_dia.dia.dia,
                    )
                    if item >= fecha_clase and item not in protected_dates
                ]
                HorarioAulaCursoExclusion.objects.bulk_create(
                    [
                        HorarioAulaCursoExclusion(
                            horario_aula_curso=horario_aula_curso,
                            fecha=item,
                        )
                        for item in recurrence_dates
                    ],
                    ignore_conflicts=True,
                )
            else:
                self.delete_clase_assignment(clase)
                deleted_count = 1

            if horario_aula_curso.fecha:
                self._cleanup_empty_schedule_and_aula_curso(horario_aula_curso)
            elif not delete_following:
                HorarioAulaCursoExclusion.objects.get_or_create(
                    horario_aula_curso=horario_aula_curso,
                    fecha=fecha_clase,
                )
                self._cleanup_empty_schedule_and_aula_curso(
                    horario_aula_curso,
                    self.get_schedule_period(curso, fecha_clase),
                )
            else:
                self._cleanup_empty_schedule_and_aula_curso(horario_aula_curso, curso_periodo)
        if delete_following:
            messages.success(
                request,
                f"Se eliminaron {deleted_count} clase(s) y las siguientes ocurrencias de ese horario.",
            )
            if protected_count:
                messages.warning(
                    request,
                    f"Se conservaron {protected_count} clase(s) ya dictadas.",
                )
        else:
            messages.success(
                request,
                "Clase y horario de ese dia eliminados correctamente. Las demas fechas se conservaron.",
            )
        return self.redirect_to_planning(curso)

    def handle_delete_schedule_occurrence(self, request):
        curso = self.get_request_curso(request)
        if not curso:
            messages.error(request, "Selecciona un grupo valido para eliminar la fecha del horario.")
            return self.redirect_to_planning()
        if request.POST.get("confirm_delete_occurrence") != "1":
            messages.error(request, "Confirma la eliminacion de la fecha seleccionada.")
            return self.redirect_to_planning(curso)
        try:
            fecha_clase = date.fromisoformat(request.POST.get("fecha") or "")
        except ValueError:
            messages.error(request, "La fecha seleccionada no es valida.")
            return self.redirect_to_planning(curso)
        if fecha_clase < timezone.localdate():
            messages.error(request, "No se puede eliminar una fecha anterior a hoy.")
            return self.redirect_to_planning(curso)

        delete_following = request.POST.get("delete_following_occurrence") == "1"
        deleted_following_count = 0
        protected_count = 0
        with transaction.atomic():
            horario = get_object_or_404(
                HorarioAulaCurso.objects.select_for_update().select_related("horario_dia__dia", "aula_curso"),
                pk=request.POST.get("horario_aula_curso"),
                aula_curso__curso=curso,
            )
            curso_periodo = self.get_schedule_period(curso, fecha_clase)
            expected_day = self.weekday_to_dia().get(fecha_clase.weekday())
            if (
                not curso_periodo
                or horario.horario_dia.dia.dia != expected_day
                or (horario.fecha and horario.fecha != fecha_clase)
            ):
                messages.error(request, "La fecha seleccionada no corresponde al horario del grupo.")
                return self.redirect_to_planning(curso)

            if delete_following and horario.fecha is None:
                future_classes = list(
                    Clase.objects.select_for_update()
                    .filter(
                        horario_aula_curso=horario,
                        fecha__gte=fecha_clase,
                        fecha__lte=curso_periodo.periodo.fecha_fin,
                    )
                    .order_by("fecha")
                )
                protected_dates = set()
                for future_class in future_classes:
                    if self.class_has_been_given(future_class):
                        protected_dates.add(future_class.fecha)
                        protected_count += 1
                        continue
                    self.delete_clase_assignment(future_class)
                    deleted_following_count += 1

                recurrence_dates = [
                    item
                    for item in self.period_dates_for_day(
                        curso_periodo.periodo,
                        horario.horario_dia.dia.dia,
                    )
                    if item >= fecha_clase and item not in protected_dates
                ]
                HorarioAulaCursoExclusion.objects.bulk_create(
                    [
                        HorarioAulaCursoExclusion(
                            horario_aula_curso=horario,
                            fecha=item,
                        )
                        for item in recurrence_dates
                    ],
                    ignore_conflicts=True,
                )
                self._cleanup_empty_schedule_and_aula_curso(horario, curso_periodo)
            else:
                clase = Clase.objects.select_for_update().filter(
                    horario_aula_curso=horario,
                    fecha=fecha_clase,
                ).first()
                if clase:
                    if self.class_has_been_given(clase):
                        messages.error(request, "No se puede eliminar una clase que ya fue dictada.")
                        return self.redirect_to_planning(curso)
                    self.delete_clase_assignment(clase)

                if horario.fecha:
                    self._cleanup_empty_schedule_and_aula_curso(horario, curso_periodo)
                else:
                    HorarioAulaCursoExclusion.objects.get_or_create(
                        horario_aula_curso=horario,
                        fecha=fecha_clase,
                    )
                    self._cleanup_empty_schedule_and_aula_curso(horario, curso_periodo)

        if delete_following:
            messages.success(
                request,
                "Se eliminó esta fecha y todas las ocurrencias siguientes del horario.",
            )
            if protected_count:
                messages.warning(
                    request,
                    f"Se conservaron {protected_count} clase(s) ya dictadas.",
                )
        else:
            messages.success(
                request,
                "La fecha vacia del horario y cualquier planificacion residual fueron eliminadas correctamente.",
            )
        return self.redirect_to_planning(curso)

    def handle_delete_schedule(self, request):
        curso = self.get_request_curso(request)
        if not curso:
            messages.error(request, "Selecciona un grupo valido para eliminar el horario.")
            return self.redirect_to_planning()
        with transaction.atomic():
            try:
                horario = HorarioAulaCurso.objects.select_for_update().select_related("aula_curso").get(
                    pk=request.POST.get("schedule_horario_aula_curso"), aula_curso__curso=curso
                )
            except (HorarioAulaCurso.DoesNotExist, TypeError, ValueError):
                messages.error(request, "Selecciona un horario valido para eliminar.")
                return self.redirect_to_planning(curso)
            aula_curso = horario.aula_curso
            clases = list(Clase.objects.select_for_update().filter(horario_aula_curso=horario))
            if clases:
                if request.POST.get("confirm_delete_classes") != str(len(clases)):
                    messages.error(
                        request,
                        "Confirma la eliminacion definitiva de todas las clases del horario; si cambio la cantidad, recarga la pagina.",
                    )
                    return self.redirect_to_planning(curso)
                for clase in clases:
                    self.delete_clase_assignment(clase)
            horario.delete()
            if aula_curso and not HorarioAulaCurso.objects.filter(aula_curso=aula_curso).exists():
                aula_curso.delete()
        messages.success(
            request,
            "Horario, clases y planificaciones eliminados correctamente. Ya puedes crear un horario nuevo.",
        )
        return self.redirect_to_planning(curso)

    def get_request_curso_id(self, request):
        return request.POST.get("curso") or request.GET.get("curso") or ""

    def get_request_curso(self, request):
        curso_id = self.get_request_curso_id(request)
        if not curso_id:
            return None
        try:
            return Curso.objects.filter(pk=curso_id).first()
        except (TypeError, ValueError):
            return None

    def redirect_to_planning(self, curso=None):
        redirect_url = reverse_lazy("academico:planificacion_academica")
        if curso:
            redirect_url = f"{redirect_url}?curso={curso.pk}"
        return redirect(redirect_url)

    def handle_add_schedule(self, request):
        curso = self.get_request_curso(request)
        if not curso:
            messages.error(request, "Selecciona un grupo valido para agregar el horario.")
            return self.redirect_to_planning()

        schedule_form = HorarioDistribucionItemForm(request.POST, prefix="schedule")
        generar_periodo = request.POST.get("generar_periodo", "on") == "on"
        fecha_horario, fecha_error = self.get_schedule_date(request)
        if schedule_form.is_valid():
            if fecha_error:
                schedule_form.add_error(None, fecha_error)
            elif not schedule_form.has_schedule_data():
                schedule_form.add_error(None, "Completa aula, dia y horas para agregar el horario.")
            else:
                curso_periodo = self.get_schedule_period(curso, fecha_horario)
                if not curso_periodo:
                    schedule_form.add_error(None, "La fecha seleccionada no pertenece a un periodo del grupo.")
                elif not generar_periodo and not fecha_horario:
                    schedule_form.add_error(None, "Selecciona un espacio del calendario para crear el horario puntual.")
                elif fecha_horario and schedule_form.cleaned_data["dia"].dia != self.weekday_to_dia()[fecha_horario.weekday()]:
                    schedule_form.add_error("dia", "La fecha seleccionada no corresponde al dia del horario.")
                elif self.has_schedule_overlap(
                    schedule_form,
                    generar_periodo,
                    fecha_horario,
                    curso_periodo,
                    recurrence_start=fecha_horario if generar_periodo else None,
                ):
                    pass
                else:
                    fecha_base = None if generar_periodo else fecha_horario
                    return self.save_schedule_block(
                        request,
                        curso,
                        schedule_form,
                        fecha_base,
                        recurrence_start=fecha_horario if generar_periodo else None,
                    )
        return render(request, self.template_name, self.get_context(schedule_form=schedule_form))

    def handle_update_schedule(self, request):
        curso = self.get_request_curso(request)
        if not curso:
            messages.error(request, "Selecciona un grupo valido para editar el horario.")
            return self.redirect_to_planning()

        schedule_id = request.POST.get("schedule_horario_aula_curso")
        try:
            horario_aula_curso = HorarioAulaCurso.objects.get(pk=schedule_id, aula_curso__curso=curso)
        except (HorarioAulaCurso.DoesNotExist, TypeError, ValueError):
            messages.error(request, "Selecciona un horario valido para editar.")
            return self.redirect_to_planning(curso)
        schedule_form = HorarioDistribucionItemForm(request.POST, prefix="schedule")
        generar_periodo = request.POST.get("generar_periodo", "on") == "on"
        fecha_horario, fecha_error = self.get_schedule_date(request)
        if schedule_form.is_valid():
            if fecha_error:
                schedule_form.add_error(None, fecha_error)
            elif not schedule_form.has_schedule_data():
                schedule_form.add_error(None, "Completa aula, dia y horas para editar el horario.")
            else:
                curso_periodo = self.get_schedule_period(curso, fecha_horario)
                fecha_base = None if generar_periodo else fecha_horario
                if not curso_periodo:
                    schedule_form.add_error(None, "La fecha seleccionada no pertenece a un periodo del grupo.")
                elif not generar_periodo and not fecha_horario:
                    schedule_form.add_error(None, "Selecciona una fecha para convertir el horario en puntual.")
                elif fecha_horario and schedule_form.cleaned_data["dia"].dia != self.weekday_to_dia()[fecha_horario.weekday()]:
                    schedule_form.add_error("dia", "La fecha seleccionada no corresponde al dia del horario.")
                elif self.has_schedule_edit_lock(schedule_form, horario_aula_curso, fecha_base):
                    pass
                elif self.has_schedule_overlap(
                    schedule_form,
                    generar_periodo,
                    fecha_horario,
                    curso_periodo,
                    exclude_schedule=horario_aula_curso,
                ):
                    pass
                else:
                    return self.update_schedule_block(request, curso, horario_aula_curso, schedule_form, fecha_base)
        return render(
            request,
            self.template_name,
            self.get_context(schedule_form=schedule_form, schedule_action="update_schedule"),
        )

    def get_schedule_date(self, request):
        fecha_value = request.POST.get("schedule_fecha") or ""
        if not fecha_value:
            return None, ""
        try:
            return date.fromisoformat(fecha_value), ""
        except ValueError:
            return None, "La fecha seleccionada no es valida."

    def get_schedule_period(self, curso, fecha_horario=None):
        periodos = CursoPeriodo.objects.select_related("periodo").filter(curso=curso)
        if fecha_horario:
            return periodos.filter(
                periodo__fecha_inicio__lte=fecha_horario,
                periodo__fecha_fin__gte=fecha_horario,
            ).first()
        return periodos.order_by("-periodo__fecha_inicio").first()

    def get_schedule_parts(self, curso, schedule_form):
        aula = schedule_form.cleaned_data["aula"]
        dia = schedule_form.cleaned_data["dia"]
        hora_inicio = schedule_form.cleaned_data["hora_inicio"]
        hora_fin = schedule_form.cleaned_data["hora_fin"]
        aula_curso, _ = AulaCurso.objects.get_or_create(
            aula=aula,
            curso=curso,
            defaults={"nombre": f"{aula} - {curso}"},
        )
        horario, _ = Horario.objects.get_or_create(
            hora_inicio=hora_inicio,
            hora_fin=hora_fin,
        )
        horario_dia, _ = HorarioDia.objects.get_or_create(
            dia=dia,
            horario=horario,
        )
        return aula_curso, horario_dia

    def save_schedule_block(
        self,
        request,
        curso,
        schedule_form,
        fecha_horario=None,
        recurrence_start=None,
    ):
        reactivated = False
        with transaction.atomic():
            aula_curso, horario_dia = self.get_schedule_parts(curso, schedule_form)
            horario_aula_curso, created = HorarioAulaCurso.objects.get_or_create(
                aula_curso=aula_curso,
                horario_dia=horario_dia,
                fecha=fecha_horario,
            )
            if fecha_horario is None and recurrence_start:
                curso_periodo = self.get_schedule_period(curso, recurrence_start)
                deleted_exclusions, _ = horario_aula_curso.exclusiones.filter(
                    fecha__gte=recurrence_start,
                    fecha__lte=curso_periodo.periodo.fecha_fin,
                ).delete()
                reactivated = bool(deleted_exclusions)
                prior_dates = [
                    item
                    for item in self.period_dates_for_day(
                        curso_periodo.periodo,
                        horario_dia.dia.dia,
                    )
                    if item < recurrence_start
                ]
                HorarioAulaCursoExclusion.objects.bulk_create(
                    [
                        HorarioAulaCursoExclusion(
                            horario_aula_curso=horario_aula_curso,
                            fecha=item,
                        )
                        for item in prior_dates
                    ],
                    ignore_conflicts=True,
                )
        if created:
            if fecha_horario:
                messages.success(request, "Horario agregado solo para la fecha seleccionada.")
            elif recurrence_start:
                messages.success(
                    request,
                    f"Horario agregado desde el {recurrence_start:%d/%m/%Y} hasta el final del periodo.",
                )
            else:
                messages.success(request, "Horario agregado al calendario del grupo.")
        elif reactivated:
            messages.success(
                request,
                f"Horario reactivado desde el {recurrence_start:%d/%m/%Y} hasta el final del periodo.",
            )
        else:
            messages.info(request, "Ese horario ya estaba agregado al grupo.")
        return self.redirect_to_planning(curso)

    def update_schedule_block(self, request, curso, horario_aula_curso, schedule_form, fecha_horario=None):
        with transaction.atomic():
            old_aula_curso = horario_aula_curso.aula_curso
            aula_curso, horario_dia = self.get_schedule_parts(curso, schedule_form)
            clear_exclusions = (
                horario_aula_curso.horario_dia.dia_id != horario_dia.dia_id
                or horario_aula_curso.fecha != fecha_horario
            )
            horario_aula_curso.aula_curso = aula_curso
            horario_aula_curso.horario_dia = horario_dia
            horario_aula_curso.fecha = fecha_horario
            horario_aula_curso.save(update_fields=["aula_curso", "horario_dia", "fecha"])
            if clear_exclusions:
                horario_aula_curso.exclusiones.all().delete()
            if (
                old_aula_curso
                and old_aula_curso.pk != aula_curso.pk
                and not HorarioAulaCurso.objects.filter(aula_curso=old_aula_curso).exists()
            ):
                old_aula_curso.delete()
        messages.success(request, "Horario actualizado correctamente.")
        return self.redirect_to_planning(curso)

    def weekday_to_dia(self):
        return {
            0: "Lunes",
            1: "Martes",
            2: "Miercoles",
            3: "Jueves",
            4: "Viernes",
            5: "Sabado",
            6: "Domingo",
        }

    def period_dates_for_day(self, periodo, dia_name):
        weekday_lookup = {name: weekday for weekday, name in self.weekday_to_dia().items()}
        target_weekday = weekday_lookup.get(dia_name)
        if target_weekday is None:
            return []
        dates = []
        current_date = periodo.fecha_inicio
        while current_date <= periodo.fecha_fin:
            if current_date.weekday() == target_weekday:
                dates.append(current_date)
            current_date += timedelta(days=1)
        return dates

    def has_schedule_edit_lock(self, schedule_form, horario_aula_curso, fecha_horario):
        clases = Clase.objects.filter(horario_aula_curso=horario_aula_curso)
        if clases.filter(estado_planificacion__in=CLASS_ASSIGNMENT_LOCK_STATES).exists():
            schedule_form.add_error(None, "No se puede modificar el horario porque tiene una planificacion enviada o aprobada.")
            return True
        if clases.filter(fecha__lt=timezone.localdate()).exists():
            schedule_form.add_error(None, "No se puede modificar el horario porque tiene clases anteriores a hoy.")
            return True
        day_changed = horario_aula_curso.horario_dia.dia_id != schedule_form.cleaned_data["dia"].pk
        scope_changed = horario_aula_curso.fecha != fecha_horario
        if (day_changed or scope_changed) and clases.exists():
            schedule_form.add_error(
                None,
                "No se puede cambiar el dia o alcance de un horario que ya tiene clases planificadas.",
            )
            return True
        return False

    def has_schedule_overlap(
        self,
        schedule_form,
        generar_periodo,
        fecha_horario,
        curso_periodo,
        exclude_schedule=None,
        recurrence_start=None,
    ):
        aula = schedule_form.cleaned_data["aula"]
        dia = schedule_form.cleaned_data["dia"]
        hora_inicio = schedule_form.cleaned_data["hora_inicio"]
        hora_fin = schedule_form.cleaned_data["hora_fin"]
        conflicts = HorarioAulaCurso.objects.select_related(
            "aula_curso__curso",
            "horario_dia__horario",
        ).filter(
            aula_curso__aula=aula,
            aula_curso__curso__activo=True,
            horario_dia__dia=dia,
            horario_dia__horario__hora_inicio__lt=hora_fin,
            horario_dia__horario__hora_fin__gt=hora_inicio,
        )
        if exclude_schedule:
            conflicts = conflicts.exclude(pk=exclude_schedule.pk)
        if generar_periodo:
            period_dates = self.period_dates_for_day(curso_periodo.periodo, dia.dia)
            if recurrence_start:
                period_dates = [item for item in period_dates if item >= recurrence_start]
            candidate_list = list(conflicts.filter(Q(fecha__isnull=True) | Q(fecha__in=period_dates)))
            periods_by_curso = _active_periods_by_curso_ids(
                {c.aula_curso.curso_id for c in candidate_list if c.fecha is None}
            )
            conflict = None
            for candidate in candidate_list:
                if candidate.fecha:
                    conflict = candidate
                    break
                if _recurring_schedule_conflicts_on_dates(candidate, period_dates, periods_by_curso):
                    conflict = candidate
                    break
        else:
            candidate_list = list(
                conflicts.annotate(
                    excluded_on_date=Exists(
                        HorarioAulaCursoExclusion.objects.filter(
                            horario_aula_curso_id=OuterRef("pk"),
                            fecha=fecha_horario,
                        )
                    )
                ).filter(
                    Q(fecha=fecha_horario)
                    | Q(fecha__isnull=True, excluded_on_date=False)
                )
            )
            periods_by_curso = _active_periods_by_curso_ids(
                {c.aula_curso.curso_id for c in candidate_list if c.fecha is None}
            )
            conflict = None
            for candidate in candidate_list:
                if candidate.fecha == fecha_horario:
                    conflict = candidate
                    break
                if _recurring_schedule_conflicts_on_dates(candidate, [fecha_horario], periods_by_curso):
                    conflict = candidate
                    break
        if not conflict:
            return False

        horario = conflict.horario_dia.horario
        fecha_label = f" el {conflict.fecha:%d/%m/%Y}" if conflict.fecha else " en el periodo"
        schedule_form.add_error(
            "hora_inicio",
            (
                f"El aula {aula} ya esta asignada al grupo {conflict.aula_curso.curso} "
                f"{fecha_label} de {horario.hora_inicio:%H:%M} a {horario.hora_fin:%H:%M}."
            ),
        )
        return True

    def handle_assign_class(self, request):
        curso = self.get_request_curso(request)
        if not curso:
            messages.error(request, "Selecciona un grupo valido para asignar la clase.")
            return self.redirect_to_planning()

        horario_id = request.POST.get("horario_aula_curso")
        if horario_id:
            fecha_value = request.POST.get("fecha") or ""
            horario_aula_curso = get_object_or_404(
                HorarioAulaCurso,
                pk=horario_id,
                aula_curso__curso=curso,
            )
            try:
                fecha_clase = date.fromisoformat(fecha_value)
            except ValueError:
                messages.error(request, "La fecha seleccionada no es valida.")
                return redirect(f"{reverse_lazy('academico:planificacion_academica')}?curso={curso.pk}")

            curso_periodo = (
                CursoPeriodo.objects.select_related("periodo")
                .filter(curso=curso, periodo__fecha_inicio__lte=fecha_clase, periodo__fecha_fin__gte=fecha_clase)
                .first()
            )
            weekday_to_dia = self.weekday_to_dia()
            if (
                not curso_periodo
                or horario_aula_curso.horario_dia.dia.dia != weekday_to_dia[fecha_clase.weekday()]
                or (horario_aula_curso.fecha and horario_aula_curso.fecha != fecha_clase)
            ):
                messages.error(request, "La fecha seleccionada no corresponde al horario del grupo.")
                return redirect(f"{reverse_lazy('academico:planificacion_academica')}?curso={curso.pk}")
            if HorarioAulaCursoExclusion.objects.filter(
                horario_aula_curso=horario_aula_curso,
                fecha=fecha_clase,
            ).exists():
                messages.error(request, "El horario fue eliminado para esta fecha.")
                return redirect(f"{reverse_lazy('academico:planificacion_academica')}?curso={curso.pk}")

            materia_id = request.POST.get("materia") or ""
            docente_value = request.POST.get("docente") or ""
            asignar_periodo = request.POST.get("asignar_periodo") == "on" and not horario_aula_curso.fecha
            today = timezone.localdate()
            if fecha_clase < today:
                messages.error(request, "No se puede modificar una clase con fecha anterior a hoy.")
                return redirect(f"{reverse_lazy('academico:planificacion_academica')}?curso={curso.pk}")
            selected_clase = Clase.objects.filter(horario_aula_curso=horario_aula_curso, fecha=fecha_clase).first()
            if selected_clase and selected_clase.estado_planificacion in CLASS_ASSIGNMENT_LOCK_STATES and not asignar_periodo:
                messages.error(request, CLASS_ASSIGNMENT_LOCK_MESSAGE)
                return redirect(f"{reverse_lazy('academico:planificacion_academica')}?curso={curso.pk}")
            if docente_value and not materia_id:
                messages.error(request, "Asigna una materia antes de asignar docente.")
                return redirect(f"{reverse_lazy('academico:planificacion_academica')}?curso={curso.pk}")

            materia_grupo = None
            if materia_id:
                materia_grupo = self.get_materia_curso_for_assignment(curso, materia_id)
                if not materia_grupo:
                    messages.error(request, "La materia seleccionada no existe.")
                    return redirect(f"{reverse_lazy('academico:planificacion_academica')}?curso={curso.pk}")
            docente = None
            if docente_value and docente_value != "__none__":
                docente = get_object_or_404(Partner, pk=docente_value, es_docente=True, activo=True)
            update_subject_docente = bool(asignar_periodo and materia_grupo and docente)
            docente_override = bool(docente_value) and not update_subject_docente
            clase_docente = docente if docente_override else None

            with transaction.atomic():
                subject_assignment_result = None
                excluded_dates = set(
                    HorarioAulaCursoExclusion.objects.filter(
                        horario_aula_curso=horario_aula_curso,
                    ).values_list("fecha", flat=True)
                )
                if update_subject_docente:
                    subject_assignment_result = assign_real_docente_to_materia_curso(
                        materia_grupo,
                        docente,
                        preserve_before_date=fecha_clase,
                    )
                    if not subject_assignment_result["ok"]:
                        messages.error(request, subject_assignment_result["message"])
                        return redirect(f"{reverse_lazy('academico:planificacion_academica')}?curso={curso.pk}")
                updated_count, locked_count = self.apply_clase_assignment(
                    horario_aula_curso,
                    fecha_clase,
                    materia_grupo,
                    clase_docente,
                    docente_override,
                )
                if asignar_periodo:
                    current_date = max(fecha_clase, today)
                    while current_date <= curso_periodo.periodo.fecha_fin:
                        if (
                            current_date != fecha_clase
                            and weekday_to_dia[current_date.weekday()] == horario_aula_curso.horario_dia.dia.dia
                            and current_date not in excluded_dates
                        ):
                            updated, locked = self.apply_clase_assignment(
                                horario_aula_curso,
                                current_date,
                                materia_grupo,
                                clase_docente,
                                docente_override,
                            )
                            updated_count += updated
                            locked_count += locked
                        current_date += timedelta(days=1)
                    action = "asignada" if materia_grupo else "removida"
                    if updated_count:
                        if subject_assignment_result:
                            messages.success(
                                request,
                                f"{docente.nombre} quedo como docente de {materia_grupo.materia}. "
                                f"Se actualizaron {updated_count} clase(s) editable(s) desde la fecha seleccionada.",
                            )
                        else:
                            messages.success(request, f"Clase {action} correctamente desde la fecha seleccionada en {updated_count} fecha(s) editable(s).")
                    elif subject_assignment_result:
                        messages.success(request, f"{docente.nombre} quedo como docente de {materia_grupo.materia}.")
                    if subject_assignment_result and subject_assignment_result["preserved_count"]:
                        messages.info(
                            request,
                            "Las clases anteriores, enviadas o aprobadas conservaron su docente original.",
                        )
                    if locked_count:
                        messages.warning(
                            request,
                            f"{locked_count} clase(s) no se modificaron porque tienen una planificacion enviada o aprobada.",
                        )
                    if not updated_count and not locked_count and not subject_assignment_result:
                        messages.info(request, "No habia clases editables para modificar en este horario.")
                elif locked_count:
                    messages.error(request, CLASS_ASSIGNMENT_LOCK_MESSAGE)
                elif materia_grupo:
                    messages.success(request, "Clase actualizada correctamente.")
                else:
                    messages.success(request, "Clase removida correctamente.")
            return redirect(f"{reverse_lazy('academico:planificacion_academica')}?curso={curso.pk}")

        messages.error(request, "Selecciona un horario del calendario para asignar la clase.")
        return redirect(f"{reverse_lazy('academico:planificacion_academica')}?curso={curso.pk}")

    def apply_clase_assignment(self, horario_aula_curso, fecha_clase, materia_grupo, docente=None, docente_override=False):
        clase = Clase.objects.filter(horario_aula_curso=horario_aula_curso, fecha=fecha_clase).first()
        if clase and clase.estado_planificacion in CLASS_ASSIGNMENT_LOCK_STATES:
            return 0, 1
        if not materia_grupo:
            if clase:
                self.delete_clase_assignment(clase)
                return 1, 0
            return 0, 0
        if not clase:
            Clase.objects.create(
                horario_aula_curso=horario_aula_curso,
                materia_curso=materia_grupo,
                docente=docente,
                docente_override=docente_override,
                fecha=fecha_clase,
            )
            if docente_override and docente:
                ensure_planificaciones_tema_for_docente_materia_curso(docente, materia_grupo)
            return 1, 0
        previous_docente = clase.docente if clase.docente_override and clase.docente_id else None
        previous_materia_curso = clase.materia_curso if previous_docente else None
        update_fields = []
        if clase.materia_curso_id != materia_grupo.pk:
            reset_fields = self.reset_clase_planificacion(clase)
            clase.materia_curso = materia_grupo
            update_fields.extend(["materia_curso", *reset_fields])
        docente_id = docente.pk if docente else None
        if clase.docente_id != docente_id:
            clase.docente = docente
            update_fields.append("docente")
        if clase.docente_override != docente_override:
            clase.docente_override = docente_override
            update_fields.append("docente_override")
        if update_fields:
            clase.save(update_fields=update_fields)
        if docente_override and docente:
            ensure_planificaciones_tema_for_docente_materia_curso(docente, materia_grupo)
        cleanup_auto_planificaciones_tema_for_docente_materia_curso(previous_docente, previous_materia_curso)
        return 1, 0

    def delete_clase_assignment(self, clase):
        previous_docente = clase.docente if clase.docente_override and clase.docente_id else None
        previous_materia_curso = clase.materia_curso if previous_docente else None
        self.clear_clase_relations(clase)
        clase.delete()
        cleanup_auto_planificaciones_tema_for_docente_materia_curso(previous_docente, previous_materia_curso)

    def reset_clase_planificacion(self, clase):
        self.clear_clase_relations(clase)
        clase.tema = None
        clase.subtema = None
        clase.descripcion = ""
        clase.estado_planificacion = "pendiente"
        clase.notas_revision = ""
        clase.observaciones_revision = {}
        clase.revisado_por = None
        clase.fecha_revision = None
        clase.asistencia_cerrada = False
        clase.asistencia_cierre_automatico = False
        clase.asistencia_cerrada_por = None
        clase.fecha_cierre_asistencia = None
        clase.revision_tema_ok = False
        clase.revision_detalle_ok = False
        clase.revision_competencias_ok = False
        clase.revision_estrategias_ok = False
        clase.revision_recursos_ok = False
        return [
            "tema",
            "subtema",
            "descripcion",
            "estado_planificacion",
            "notas_revision",
            "observaciones_revision",
            "revisado_por",
            "fecha_revision",
            "asistencia_cerrada",
            "asistencia_cierre_automatico",
            "asistencia_cerrada_por",
            "fecha_cierre_asistencia",
            "revision_tema_ok",
            "revision_detalle_ok",
            "revision_competencias_ok",
            "revision_estrategias_ok",
            "revision_recursos_ok",
        ]

    def clear_clase_relations(self, clase):
        clase.clase_temas.all().delete()
        clase.clase_subtemas.all().delete()
        clase.competencias.clear()
        clase.estrategias.clear()
        clase.clase_estrategias_orden.all().delete()
        ClaseRecurso.objects.filter(clase=clase).delete()
        ClaseAsistencia.objects.filter(clase=clase).delete()
        ClaseEstudianteMovimiento.objects.filter(Q(clase_origen=clase) | Q(clase_destino=clase)).delete()
        self.delete_legacy_clase_recursos(clase.pk)

    def delete_legacy_clase_recursos(self, clase_id):
        if connection.vendor != "postgresql":
            return
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT 1
                FROM information_schema.tables
                WHERE table_schema = 'academico'
                  AND table_name = 'clase_recursos'
                """
            )
            if cursor.fetchone():
                cursor.execute("DELETE FROM academico.clase_recursos WHERE clase_id = %s", [clase_id])

    def get_context(self, schedule_form=None, schedule_action=None):
        today = timezone.localdate()
        selected_curso_id = self.request.GET.get("curso") or self.request.POST.get("curso") or ""
        active_or_upcoming_filter = Q(curso_periodos__isnull=True) | Q(
            curso_periodos__periodo__estado="activo",
            curso_periodos__periodo__fecha_fin__gte=today,
        )
        if str(selected_curso_id).isdigit():
            active_or_upcoming_filter |= Q(pk=int(selected_curso_id))
        cursos = (
            Curso.objects.filter(activo=True)
            .filter(active_or_upcoming_filter)
            .distinct()
            .order_by("nombre")
        )
        materias = list(Materia.objects.order_by("nombre"))
        materias_asignables = []
        docentes = list(Partner.objects.filter(es_docente=True, activo=True).order_by("nombre"))
        selected_curso = None
        selected_curso_periodo = None
        unassigned_alert = None
        rows = []
        calendar_events = []
        calendar_default_date = timezone.localdate().isoformat()
        schedule_form = schedule_form or HorarioDistribucionItemForm(prefix="schedule")
        dias_by_name = {item.dia: item.pk for item in Dia.objects.all()}
        weekday_dia_ids = {
            0: dias_by_name.get("Domingo"),
            1: dias_by_name.get("Lunes"),
            2: dias_by_name.get("Martes"),
            3: dias_by_name.get("Miercoles"),
            4: dias_by_name.get("Jueves"),
            5: dias_by_name.get("Viernes"),
            6: dias_by_name.get("Sabado"),
        }
        dia_labels = {str(pk): name for name, pk in dias_by_name.items() if pk}
        schedule_period_enabled = True
        if schedule_form.is_bound:
            schedule_period_enabled = self.request.POST.get("generar_periodo", "on") == "on"
        schedule_action = schedule_action or self.request.POST.get("planning_action") or "add_schedule"
        if schedule_action not in {"add_schedule", "update_schedule"}:
            schedule_action = "add_schedule"

        if selected_curso_id:
            try:
                selected_curso = Curso.objects.filter(pk=selected_curso_id).first()
            except (TypeError, ValueError):
                selected_curso = None
        if selected_curso_id and not selected_curso:
            selected_curso_id = ""
        if selected_curso:
            materias_by_id = {item.pk: item for item in materias}
            materias_asignables = list(self.get_assignable_materias(selected_curso))
            unassigned_alert = clases_sin_docente_alert(curso=selected_curso, include_items=False)
            selected_curso_periodo = (
                CursoPeriodo.objects.select_related("periodo")
                .filter(curso=selected_curso)
                .order_by("-periodo__fecha_inicio")
                .first()
            )
            horarios = HorarioAulaCurso.objects.select_related(
                "aula_curso__aula",
                "aula_curso__curso",
                "horario_dia__dia",
                "horario_dia__horario",
            ).filter(aula_curso__curso=selected_curso)
            if selected_curso_periodo:
                periodo = selected_curso_periodo.periodo
                horarios = horarios.filter(Q(fecha__isnull=True) | Q(fecha__gte=periodo.fecha_inicio, fecha__lte=periodo.fecha_fin))
            else:
                horarios = horarios.filter(fecha__isnull=True)
            horarios = list(
                horarios.order_by(
                    "horario_dia__horario__hora_inicio",
                    "horario_dia__horario__hora_fin",
                    "horario_dia__dia__id",
                    "fecha",
                    "aula_curso__aula__nombre",
                )
            )
            horarios_con_clases = dict(
                Clase.objects.filter(horario_aula_curso__in=horarios)
                .order_by().values("horario_aula_curso_id").annotate(total=Count("pk"))
                .values_list("horario_aula_curso_id", "total")
            )
            fechas_excluidas = set(
                HorarioAulaCursoExclusion.objects.filter(
                    horario_aula_curso__in=horarios,
                ).values_list("horario_aula_curso_id", "fecha")
            )
            clases = {}
            docentes_by_materia_curso = {}
            if selected_curso_periodo:
                clases = {
                    (item.horario_aula_curso_id, item.fecha): item
                    for item in Clase.objects.select_related("materia_curso__materia", "docente")
                    .annotate(
                        has_hora_docente=Exists(
                            ClaseHoraDocente.objects.filter(clase_id=OuterRef("pk"))
                        )
                    )
                    .filter(
                        horario_aula_curso__in=horarios,
                        fecha__gte=selected_curso_periodo.periodo.fecha_inicio,
                        fecha__lte=selected_curso_periodo.periodo.fecha_fin,
                    )
                }
                for item in ProfesorMateriaCurso.objects.select_related("partner").filter(
                    materia_curso__grupo=selected_curso,
                    auto_generada_por_clases=False,
                ):
                    docentes_by_materia_curso.setdefault(item.materia_curso_id, []).append(item.partner)

            if selected_curso_periodo:
                weekday_to_dia = self.weekday_to_dia()
                current_date = selected_curso_periodo.periodo.fecha_inicio
                end_date = selected_curso_periodo.periodo.fecha_fin
                today = timezone.localdate()
                if current_date <= today <= end_date:
                    calendar_default_date = today.isoformat()
                else:
                    calendar_default_date = current_date.isoformat()
                while current_date <= end_date:
                    day_name = weekday_to_dia[current_date.weekday()]
                    blocks = []
                    for horario_aula_curso in horarios:
                        if horario_aula_curso.horario_dia.dia.dia != day_name:
                            continue
                        if horario_aula_curso.fecha and horario_aula_curso.fecha != current_date:
                            continue
                        if (horario_aula_curso.pk, current_date) in fechas_excluidas:
                            continue

                        horario = horario_aula_curso.horario_dia.horario
                        clase = clases.get((horario_aula_curso.pk, current_date))
                        materia_id = clase.materia_curso.materia_id if clase else None
                        materia = materias_by_id.get(materia_id)
                        clase_docentes = []
                        if clase:
                            if clase.docente_override:
                                clase_docentes = [clase.docente] if clase.docente_id else []
                            else:
                                clase_docentes = docentes_by_materia_curso.get(clase.materia_curso_id, [])
                        docente_label = ", ".join(docente.nombre for docente in clase_docentes)
                        sin_docente = bool(clase and materia and not clase_docentes)
                        event_color = "#fef3c7" if sin_docente else (materia.color if materia else "#dff1ff")
                        title_parts = [
                            str(horario_aula_curso.aula_curso.aula),
                            getattr(materia, "nombre_corto", None) or getattr(materia, "nombre", "Sin materia"),
                        ]
                        if docente_label:
                            title_parts.append(docente_label)
                        elif sin_docente:
                            title_parts.append("Sin docente asignado")

                        planning_locked = bool(clase and clase.estado_planificacion in CLASS_ASSIGNMENT_LOCK_STATES)
                        single_date = bool(horario_aula_curso.fecha)
                        class_name = "materia-event sin-docente-event" if sin_docente else ("materia-event" if materia else "sin-materia-event")
                        if single_date:
                            class_name = f"{class_name} single-date-event"
                        is_past_date = current_date < today
                        editable_date = not is_past_date and not planning_locked
                        if is_past_date:
                            class_name = f"{class_name} fecha-pasada-event"
                        if planning_locked:
                            class_name = f"{class_name} approved-locked-event"
                        locked_reason = ""
                        if planning_locked:
                            locked_reason = CLASS_ASSIGNMENT_LOCK_MESSAGE
                        elif is_past_date:
                            locked_reason = "No se puede modificar una clase con fecha anterior a hoy."

                        blocks.append(
                            {
                                "id": horario_aula_curso.pk,
                                "aula": horario_aula_curso.aula_curso.aula,
                                "hora": f"{horario.hora_inicio:%H:%M} - {horario.hora_fin:%H:%M}",
                                "materia_id": materia_id,
                            }
                        )
                        calendar_events.append(
                            {
                                "id": f"{horario_aula_curso.pk}-{current_date.isoformat()}",
                                "horarioId": horario_aula_curso.pk,
                                "claseId": clase.pk if clase else None,
                                "canDeleteClass": bool(
                                    clase
                                    and self.can_delete_class(self.request.user)
                                    and not is_past_date
                                    and not clase.asistencia_cerrada
                                    and not getattr(clase, "has_hora_docente", False)
                                ),
                                "canDeleteEmptyOccurrence": bool(
                                    not clase
                                    and self.can_delete_class(self.request.user)
                                    and not is_past_date
                                ),
                                "canResetPlanning": bool(self.request.user.is_superuser and clase),
                                "canDeleteSchedule": self.can_delete_schedule(self.request.user),
                                "scheduleClassCount": horarios_con_clases.get(horario_aula_curso.pk, 0),
                                "fecha": current_date.isoformat(),
                                "title": " · ".join(title_parts),
                                "start": f"{current_date.isoformat()}T{horario.hora_inicio:%H:%M:%S}",
                                "end": f"{current_date.isoformat()}T{horario.hora_fin:%H:%M:%S}",
                                "allDay": False,
                                "className": class_name,
                                "color": event_color,
                                "backgroundColor": event_color,
                                "borderColor": "#f59e0b" if sin_docente else event_color,
                                "textColor": "#92400e" if sin_docente else (readable_text_color(event_color) if materia else "#7c3aed"),
                                "aula": str(horario_aula_curso.aula_curso.aula),
                                "aulaId": horario_aula_curso.aula_curso.aula_id,
                                "diaId": horario_aula_curso.horario_dia.dia_id,
                                "hora": f"{horario.hora_inicio:%H:%M} - {horario.hora_fin:%H:%M}",
                                "horaInicio": f"{horario.hora_inicio:%H:%M}",
                                "horaFin": f"{horario.hora_fin:%H:%M}",
                                "materiaId": materia_id or "",
                                "materia": getattr(materia, "nombre", "") if materia else "",
                                "docenteId": self.get_docente_field_value(clase),
                                "docente": docente_label or ("Sin docente asignado" if sin_docente else ""),
                                "editableDate": editable_date,
                                "lockedReason": locked_reason,
                                "singleDate": single_date,
                                "scope": "Solo esta fecha" if single_date else "Todo el periodo",
                            }
                        )
                    if blocks:
                        rows.append({"fecha": current_date, "dia": day_name, "blocks": blocks})
                    current_date += timedelta(days=1)

            calendar_min_hour = 7
            calendar_max_hour = 20
            calendar_first_hour = 14
            if horarios:
                min_h = min(h.horario_dia.horario.hora_inicio.hour for h in horarios)
                max_h = max(
                    h.horario_dia.horario.hora_fin.hour + (1 if h.horario_dia.horario.hora_fin.minute else 0)
                    for h in horarios
                )
                calendar_min_hour = max(7, min_h - 1)
                calendar_max_hour = min(22, max(max_h + 1, calendar_min_hour + 4))
                calendar_first_hour = calendar_min_hour

            occupied_events = []
            if selected_curso_periodo:
                p_start = selected_curso_periodo.periodo.fecha_inicio
                p_end = selected_curso_periodo.periodo.fecha_fin
                other_schedules = list(
                    HorarioAulaCurso.objects.select_related(
                        "aula_curso__aula",
                        "aula_curso__curso",
                        "horario_dia__dia",
                        "horario_dia__horario",
                    )
                    .filter(
                        aula_curso__curso__activo=True,
                    )
                    .exclude(aula_curso__curso=selected_curso)
                    .filter(Q(fecha__isnull=True) | Q(fecha__gte=p_start, fecha__lte=p_end))
                )
                other_periods_map = _active_periods_by_curso_ids(
                    {item.aula_curso.curso_id for item in other_schedules if item.fecha is None}
                )
                other_exclusions = defaultdict(set)
                recurring_other_ids = [item.pk for item in other_schedules if item.fecha is None]
                if recurring_other_ids:
                    for hac_id, exc_date in HorarioAulaCursoExclusion.objects.filter(
                        horario_aula_curso_id__in=recurring_other_ids,
                        fecha__gte=p_start,
                        fecha__lte=p_end,
                    ).values_list("horario_aula_curso_id", "fecha"):
                        other_exclusions[hac_id].add(exc_date)

                weekday_to_dia = self.weekday_to_dia()
                cur_range = [(p_start, p_end)]
                for other in other_schedules:
                    if other.fecha is None:
                        cand_ranges = _schedule_candidate_active_ranges(other, other_periods_map)
                        if not _periods_overlap(cur_range, cand_ranges):
                            continue
                        occ_dates = []
                        d = p_start
                        dia_name = other.horario_dia.dia.dia
                        while d <= p_end:
                            if weekday_to_dia[d.weekday()] == dia_name and d not in other_exclusions.get(other.pk, ()):
                                if cand_ranges is None or any(s <= d <= e for s, e in cand_ranges):
                                    occ_dates.append(d)
                            d += timedelta(days=1)
                    else:
                        occ_dates = [other.fecha]

                    other_h = other.horario_dia.horario
                    for occ_date in occ_dates:
                        occupied_events.append(
                            {
                                "id": f"occ-{other.pk}-{occ_date.isoformat()}",
                                "isOccupiedRef": True,
                                "title": f"Ocupado · {other.aula_curso.aula} · {other.aula_curso.curso}",
                                "start": f"{occ_date.isoformat()}T{other_h.hora_inicio:%H:%M:%S}",
                                "end": f"{occ_date.isoformat()}T{other_h.hora_fin:%H:%M:%S}",
                                "allDay": False,
                                "className": "occupied-ref-event",
                                "color": "#e2e8f0",
                                "backgroundColor": "#f1f5f9",
                                "borderColor": "#cbd5e1",
                                "textColor": "#475569",
                                "aula": str(other.aula_curso.aula),
                                "grupo": str(other.aula_curso.curso),
                                "hora": f"{other_h.hora_inicio:%H:%M} - {other_h.hora_fin:%H:%M}",
                            }
                        )

        return {
            "title": "Planificacion academica",
            "periodo_create_url": reverse_lazy("academico:periodo_nuevo"),
            "cursos": cursos,
            "materias": materias,
            "materias_asignables": materias_asignables,
            "docentes": docentes,
            "rows": rows,
            "calendar_events_json": json.dumps(calendar_events),
            "occupied_events_json": json.dumps(occupied_events if selected_curso else []),
            "calendar_min_hour": calendar_min_hour if selected_curso else 7,
            "calendar_max_hour": calendar_max_hour if selected_curso else 20,
            "calendar_first_hour": calendar_first_hour if selected_curso else 14,
            "calendar_default_date": calendar_default_date,
            "selected_curso": selected_curso,
            "selected_curso_periodo": selected_curso_periodo,
            "selected_curso_id": selected_curso_id,
            "schedule_form": schedule_form,
            "schedule_form_has_errors": schedule_form.is_bound and bool(schedule_form.errors),
            "schedule_action": schedule_action,
            "schedule_edit_id": self.request.POST.get("schedule_horario_aula_curso", ""),
            "schedule_date_value": self.request.POST.get("schedule_fecha", ""),
            "weekday_dia_ids_json": json.dumps(weekday_dia_ids),
            "dia_labels_json": json.dumps(dia_labels),
            "schedule_period_enabled": schedule_period_enabled,
            "unassigned_alert": unassigned_alert,
            "can_save": self.can_save_class(self.request.user),
            "can_add_schedule": self.can_add_schedule(self.request.user),
            "can_delete_class": self.can_delete_class(self.request.user),
            "can_delete_schedule": self.can_delete_schedule(self.request.user),
        }

    def get_assignable_materias(self, curso):
        return Materia.objects.order_by("nombre")

    def get_materia_curso_for_assignment(self, curso, materia_id):
        if not str(materia_id or "").isdigit():
            return None
        materia = Materia.objects.filter(pk=materia_id).first()
        if not materia:
            return None
        materia_curso, _ = MateriaCurso.objects.get_or_create(grupo=curso, materia=materia)
        if MateriaTema.objects.filter(materia=materia).exists():
            sync_materia_temas_to_materia_curso(materia_curso)
        return materia_curso

    def get_docente_field_value(self, clase):
        if not clase or not clase.docente_override:
            return ""
        return clase.docente_id or "__none__"


class PlanificacionAcademicaExportView(LoginRequiredMixin, PermissionRequiredMixin, View):
    permission_required = "academico.view_clase"

    weekday_headers = ["Lunes", "Martes", "Miercoles", "Jueves", "Viernes", "Sabado", "Domingo"]

    def get(self, request):
        export_type = request.GET.get("tipo") or "general"
        rows = self.get_rows()
        workbook = Workbook()
        workbook.remove(workbook.active)

        if export_type == "docente":
            grouped = self.group_rows(rows, lambda row: row["docente"] or "Sin docente asignado")
            filename = "horarios_por_docente.xlsx"
        elif export_type == "aula":
            grouped = self.group_rows(rows, lambda row: row["aula"] or "Sin aula")
            filename = "horarios_por_aula.xlsx"
        else:
            grouped = {"General": rows}
            filename = "horarios_general.xlsx"

        for title, sheet_rows in grouped.items():
            self.write_sheet(workbook, title, sheet_rows)

        if not grouped:
            self.write_sheet(workbook, "General", [])

        output = BytesIO()
        workbook.save(output)
        output.seek(0)
        response = HttpResponse(
            output.getvalue(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response

    def get_rows(self):
        queryset = (
            Clase.objects.select_related(
                "materia_curso__materia",
                "materia_curso__grupo",
                "docente",
                "horario_aula_curso__aula_curso__aula",
                "horario_aula_curso__horario_dia__dia",
                "horario_aula_curso__horario_dia__horario",
            )
            .order_by(
                "fecha",
                "horario_aula_curso__horario_dia__horario__hora_inicio",
                "materia_curso__grupo__nombre",
            )
        )
        curso_id = self.request.GET.get("curso")
        if curso_id:
            queryset = queryset.filter(materia_curso__grupo_id=curso_id)

        docentes = {}
        for item in ProfesorMateriaCurso.objects.select_related("partner", "materia_curso").filter(
            auto_generada_por_clases=False
        ):
            docentes.setdefault(item.materia_curso_id, []).append(item.partner.nombre)
        rows = []
        for clase in queryset:
            horario = clase.horario_aula_curso.horario_dia.horario
            materia = clase.materia_curso.materia
            if clase.docente_override:
                docente_label = clase.docente.nombre if clase.docente_id else ""
            else:
                docente_label = ", ".join(docentes.get(clase.materia_curso_id, []))
            rows.append(
                {
                    "fecha": clase.fecha,
                    "dia": clase.horario_aula_curso.horario_dia.dia.dia,
                    "hora": f"{horario.hora_inicio:%H:%M} - {horario.hora_fin:%H:%M}",
                    "grupo": clase.materia_curso.grupo.nombre,
                    "aula": str(clase.horario_aula_curso.aula_curso.aula),
                    "materia": materia.nombre,
                    "docente": docente_label or "Sin docente asignado",
                    "color": materia.color,
                }
            )
        return rows

    def group_rows(self, rows, key_func):
        grouped = {}
        for row in rows:
            grouped.setdefault(key_func(row), []).append(row)
        return dict(sorted(grouped.items(), key=lambda item: item[0]))

    def write_sheet(self, workbook, title, rows):
        sheet = workbook.create_sheet(safe_sheet_title(title))
        title_fill = PatternFill("solid", fgColor="DCEBFF")
        header_fill = PatternFill("solid", fgColor="4F81BD")
        time_fill = PatternFill("solid", fgColor="5B9BD5")
        thin = Side(style="thin", color="D7DEE8")
        border = Border(left=thin, right=thin, top=thin, bottom=thin)
        center = Alignment(horizontal="center", vertical="center", wrap_text=True)
        schedule_alignment = Alignment(horizontal="center", vertical="top", wrap_text=True)

        sheet.merge_cells(start_row=1, start_column=1, end_row=1, end_column=8)
        title_cell = sheet.cell(row=1, column=1, value=f"Horario - {title}")
        title_cell.font = Font(bold=True, size=14, color="111827")
        title_cell.fill = title_fill
        title_cell.alignment = center

        current_row = 3
        for week_start, week_rows in self.group_rows_by_week(rows).items():
            week_end = week_start + timedelta(days=6)
            sheet.merge_cells(start_row=current_row, start_column=1, end_row=current_row, end_column=8)
            week_cell = sheet.cell(
                row=current_row,
                column=1,
                value=f"Semana {week_start:%d/%m/%Y} - {week_end:%d/%m/%Y}",
            )
            week_cell.font = Font(bold=True, color="111827")
            week_cell.fill = title_fill
            week_cell.alignment = center
            current_row += 1

            sheet.cell(row=current_row, column=1, value="Hora")
            for col, day in enumerate(self.weekday_headers, start=2):
                sheet.cell(row=current_row, column=col, value=day)
            for col in range(1, 9):
                cell = sheet.cell(row=current_row, column=col)
                cell.font = Font(bold=True, color="FFFFFF")
                cell.fill = header_fill
                cell.border = border
                cell.alignment = center
            current_row += 1

            time_slots = sorted({row["hora"] for row in week_rows})
            week_matrix = {}
            for row in week_rows:
                week_matrix.setdefault((row["hora"], row["fecha"].weekday()), []).append(row)
            for time_slot in time_slots:
                time_cell = sheet.cell(row=current_row, column=1, value=time_slot)
                time_cell.font = Font(bold=True, color="FFFFFF")
                time_cell.fill = time_fill
                time_cell.border = border
                time_cell.alignment = center
                max_lines = 1
                for weekday in range(7):
                    cell = sheet.cell(row=current_row, column=weekday + 2)
                    entries = week_matrix.get((time_slot, weekday), [])
                    if entries:
                        cell.value = "\n\n".join(self.schedule_label(item) for item in entries)
                        cell.fill = PatternFill("solid", fgColor=xlsx_color(entries[0]["color"]))
                        cell.font = Font(
                            color=xlsx_color(readable_text_color(entries[0]["color"])),
                            bold=True,
                            size=9,
                        )
                        max_lines = max(max_lines, estimated_schedule_wrapped_lines(cell.value))
                    else:
                        cell.value = ""
                        cell.fill = PatternFill("solid", fgColor="FFFFFF")
                    cell.border = border
                    cell.alignment = schedule_alignment
                sheet.row_dimensions[current_row].height = schedule_export_row_height(max_lines)
                current_row += 1

            current_row += 2

        if not rows:
            sheet.cell(row=3, column=1, value="Sin horarios registrados.")

        widths = [18] + [SCHEDULE_EXPORT_COLUMN_WIDTH] * 7
        for col, width in enumerate(widths, start=1):
            sheet.column_dimensions[get_column_letter(col)].width = width
        sheet.freeze_panes = "B5"

    def group_rows_by_week(self, rows):
        grouped = {}
        for row in rows:
            week_start = row["fecha"] - timedelta(days=row["fecha"].weekday())
            grouped.setdefault(week_start, []).append(row)
        return dict(sorted(grouped.items(), key=lambda item: item[0]))

    def schedule_label(self, row):
        parts = [row["materia"], row["grupo"], row["aula"]]
        if row["docente"]:
            parts.append(row["docente"])
        return "\n".join(parts)


class PlanificacionDocenteListView(LoginRequiredMixin, PermissionRequiredMixin, View):
    permission_required = "academico.view_profesormateriacurso"
    template_name = "academico/planificacion_docente_list.html"

    def get(self, request):
        cursos = list(Curso.objects.filter(activo=True).order_by("nombre"))
        selected_group = self.get_selected_group(cursos)
        q = (request.GET.get("q") or "").strip()
        asignaciones = self.get_asignaciones()
        if selected_group:
            asignaciones = asignaciones.filter(grupo=selected_group)
        else:
            asignaciones = asignaciones.none()
        if q:
            asignaciones = asignaciones.filter(
                Q(grupo__nombre__icontains=q)
                | Q(materia__nombre__icontains=q)
                | Q(materia__nombre_corto__icontains=q)
                | Q(
                    profesor_materia_cursos__auto_generada_por_clases=False,
                    profesor_materia_cursos__partner__nombre__icontains=q,
                )
                | Q(
                    profesor_materia_cursos__auto_generada_por_clases=False,
                    profesor_materia_cursos__partner__identificacion__icontains=q,
                )
            )
        asignaciones = list(asignaciones.distinct())
        grupos = self.group_asignaciones(asignaciones)
        active_group_summary = grupos[0] if grupos else self.empty_group_summary(selected_group)
        stats = self.get_stats(asignaciones)
        return render(
            request,
            self.template_name,
            {
                "title": "Planificacion docente",
                "docentes_disponibles": Partner.objects.filter(es_docente=True, activo=True).order_by("nombre"),
                "group_tabs": self.get_group_tabs(cursos, selected_group, q),
                "selected_group": selected_group,
                "active_group_summary": active_group_summary,
                "assignment_groups": grupos,
                "stats": stats,
                "unassigned_alert": clases_sin_docente_alert(curso=selected_group) if selected_group else clases_sin_docente_alert(),
                "can_assign_docente": can_assign_docente(request.user),
            },
        )

    def post(self, request):
        if not can_assign_docente(request.user):
            return self.handle_no_permission()

        materia_curso = get_object_or_404(
            MateriaCurso.objects.select_related("grupo", "materia"),
            pk=request.POST.get("materia_curso"),
        )
        docente_id = request.POST.get("docente") or ""
        with transaction.atomic():
            if docente_id:
                docente = get_object_or_404(Partner, pk=docente_id, es_docente=True, activo=True)
                assignment_result = assign_real_docente_to_materia_curso(materia_curso, docente)
                if not assignment_result["ok"]:
                    messages.error(request, assignment_result["message"])
                    return self.redirect_after_post(request, materia_curso)
                if assignment_result["preserved_count"] and assignment_result["replaced"]:
                    messages.success(
                        request,
                        f"{docente.nombre} tomara las clases pendientes de {materia_curso.grupo} - {materia_curso.materia}. "
                        "Las clases enviadas o aprobadas quedaron con el docente anterior.",
                    )
                else:
                    messages.success(
                        request,
                        f"{docente.nombre} asignado a {materia_curso.grupo} - {materia_curso.materia}.",
                    )
            else:
                assignment_result = remove_real_docentes_from_materia_curso(materia_curso)
                if not assignment_result["ok"]:
                    messages.error(request, assignment_result["message"])
                    return self.redirect_after_post(request, materia_curso)
                messages.success(request, f"{materia_curso.grupo} - {materia_curso.materia} quedo sin docente asignado.")

        return self.redirect_after_post(request, materia_curso)

    def redirect_after_post(self, request, materia_curso):
        redirect_url = reverse_lazy("academico:planificacion_docente")
        redirect_params = {"grupo": request.POST.get("grupo") or materia_curso.grupo_id}
        q = request.POST.get("q") or ""
        if q:
            redirect_params["q"] = q
        if redirect_params:
            redirect_url = f"{redirect_url}?{urlencode(redirect_params)}"
        return redirect(redirect_url)

    def get_selected_group(self, cursos):
        grupo_id = self.request.GET.get("grupo") or ""
        if grupo_id:
            selected = next((curso for curso in cursos if str(curso.pk) == str(grupo_id)), None)
            if selected:
                return selected

        pending_group_id = (
            MateriaCurso.objects.filter(grupo__in=cursos)
            .annotate(
                total_docentes=Count(
                    "profesor_materia_cursos",
                    filter=Q(profesor_materia_cursos__auto_generada_por_clases=False),
                    distinct=True,
                )
            )
            .filter(total_docentes=0)
            .order_by("grupo__nombre")
            .values_list("grupo_id", flat=True)
            .first()
        )
        if pending_group_id:
            return next((curso for curso in cursos if curso.pk == pending_group_id), None)
        return cursos[0] if cursos else None

    def get_asignaciones(self):
        today = timezone.localdate()
        return (
            MateriaCurso.objects.select_related("grupo", "materia")
            .prefetch_related(
                Prefetch(
                    "profesor_materia_cursos",
                    queryset=ProfesorMateriaCurso.objects.select_related("partner")
                    .filter(auto_generada_por_clases=False)
                    .order_by("partner__nombre"),
                )
            )
            .annotate(
                total_docentes=Count(
                    "profesor_materia_cursos",
                    filter=Q(profesor_materia_cursos__auto_generada_por_clases=False),
                    distinct=True,
                ),
                total_clases=Count("clases", distinct=True),
                proximas_clases=Count(
                    "clases",
                    filter=Q(clases__fecha__gte=today, clases__fecha__lte=today + timedelta(days=UNASSIGNED_CLASS_ALERT_DAYS)),
                    distinct=True,
                ),
                proxima_clase=Min("clases__fecha", filter=Q(clases__fecha__gte=today)),
            )
            .order_by("grupo__nombre", "materia__nombre")
        )

    def get_group_tabs(self, cursos, selected_group, q=""):
        rows = (
            MateriaCurso.objects.filter(grupo__in=cursos)
            .values("grupo_id")
            .annotate(
                total=Count("id", distinct=True),
                asignadas=Count(
                    "id",
                    filter=Q(profesor_materia_cursos__auto_generada_por_clases=False),
                    distinct=True,
                ),
            )
        )
        counters = {
            row["grupo_id"]: {
                "total": row["total"],
                "asignadas": row["asignadas"],
                "pendientes": row["total"] - row["asignadas"],
            }
            for row in rows
        }
        tabs = []
        base_url = reverse_lazy("academico:planificacion_docente")
        for curso in cursos:
            params = {"grupo": curso.pk}
            if q:
                params["q"] = q
            stats = counters.get(curso.pk, {"total": 0, "asignadas": 0, "pendientes": 0})
            tabs.append(
                {
                    "grupo": curso,
                    "url": f"{base_url}?{urlencode(params)}",
                    "is_active": bool(selected_group and selected_group.pk == curso.pk),
                    **stats,
                }
            )
        return tabs

    def group_asignaciones(self, asignaciones):
        grupos = []
        grouped = {}
        for materia_curso in asignaciones:
            docentes = [item.partner for item in materia_curso.profesor_materia_cursos.all()]
            item = {
                "materia_curso": materia_curso,
                "docentes": docentes,
                "docente_principal_id": docentes[0].pk if len(docentes) == 1 else "",
                "has_docente": bool(docentes),
                "total_clases": materia_curso.total_clases,
                "proximas_clases": materia_curso.proximas_clases,
                "proxima_clase": materia_curso.proxima_clase,
            }
            grouped.setdefault(materia_curso.grupo, []).append(item)

        for grupo, items in grouped.items():
            pendientes = sum(1 for item in items if not item["has_docente"])
            grupos.append(
                {
                    "grupo": grupo,
                    "items": items,
                    "total": len(items),
                    "pendientes": pendientes,
                    "asignadas": len(items) - pendientes,
                }
            )
        return grupos

    def empty_group_summary(self, selected_group):
        return {
            "grupo": selected_group,
            "items": [],
            "total": 0,
            "pendientes": 0,
            "asignadas": 0,
        }

    def get_stats(self, asignaciones):
        total = len(asignaciones)
        asignadas = sum(1 for item in asignaciones if item.total_docentes)
        return {
            "total": total,
            "asignadas": asignadas,
            "pendientes": total - asignadas,
            "docentes": Partner.objects.filter(es_docente=True, activo=True).count(),
        }


class GrupoEstudianteListView(LoginRequiredMixin, PermissionRequiredMixin, View):
    permission_required = "academico.view_grupoestudiante"
    template_name = "academico/grupo_estudiantes.html"
    STUDENT_SEARCH_FIELDS = (
        "codigo",
        "codigo_aux",
        "nombre",
        "apellido",
        "identificacion",
        "direccion",
        "telefono",
        "telefono_celular",
        "email",
        "fecha_nacimiento",
        "genero",
        "tipo",
        "ocupacion",
        "comentario",
    )
    FICHA_SEARCH_FIELDS = (
        "numero",
        "fecha",
        "edad",
        "colegio",
        "curso_grado",
        "nota_grado",
        "carrera",
        "universidad",
        "correo_estudiante",
        "correo_representante",
        "horario",
        "hora",
        "duracion",
        "forma_pago_convenio",
        "fecha_proximo_pago",
        "valor_proximo_pago",
        "valor_total_curso",
        "valor_matricula",
        "descuento",
        "abono",
        "saldo",
        "estado",
        "observacion",
    )

    def get(self, request):
        selected_group = self.get_selected_group()
        return render(request, self.template_name, self.get_context(selected_group=selected_group))

    def post(self, request):
        action = request.POST.get("assignment_action") or "assign_students"
        if action == "deactivate_student":
            return self.handle_deactivate_student(request)

        if not self.can_manage(request.user):
            return self.handle_no_permission()

        selected_group = self.get_selected_group()
        selected_period = self.get_group_period(selected_group)
        if selected_period and selected_period.estado == "cerrado":
            messages.error(request, "El periodo de este grupo esta cerrado y su historial no se puede modificar.")
            return self.redirect_to_group(selected_group)
        if action == "sync_students":
            return self.handle_sync_students(request, selected_group)
        if action == "assign_students":
            return self.handle_assign_students(request, selected_group)
        if action == "move_student":
            return self.handle_move_student(request, selected_group)
        if action == "cancel_move":
            return self.handle_cancel_move(request, selected_group)
        messages.error(request, "Accion no valida.")
        return self.redirect_to_group(selected_group)

    def handle_deactivate_student(self, request):
        if not request.user.has_perm("core.deactivate_student"):
            return self.handle_no_permission()

        selected_group = self.get_selected_group()
        available_fichas = GrupoEstudianteBulkForm(
            selected_group=selected_group,
        ).fields["fichas"].queryset
        ficha_id = request.POST.get("ficha_id")
        ficha = available_fichas.filter(pk=ficha_id).first()
        if ficha is None and selected_group:
            selected_period = self.get_group_period(selected_group)
            assignments = GrupoEstudiante.objects.filter(
                ficha_inscripcion_id=ficha_id,
                grupo=selected_group,
                estado="finalizado" if selected_period and selected_period.estado == "cerrado" else "activo",
                estudiante__activo=True,
            )
            assignments = self.filter_assignment_period(assignments, selected_period)
            assignment = assignments.select_related("ficha_inscripcion__estudiante").first()
            ficha = assignment.ficha_inscripcion if assignment else None
        if ficha is None:
            raise Http404

        estudiante = ficha.estudiante
        estudiante.activo = False
        estudiante.usuario_updated = request.user
        estudiante.save(update_fields=["activo", "usuario_updated", "actualizado"])
        messages.success(request, f"El estudiante {estudiante.nombre_completo()} fue desactivado.")
        return self.redirect_to_group(selected_group)

    def can_manage(self, user):
        return (
            user.is_superuser
            or user.has_perm("academico.add_grupoestudiante")
            or user.has_perm("academico.change_grupoestudiante")
        )

    @staticmethod
    def student_display_name(estudiante):
        return " ".join(part.strip() for part in [estudiante.apellido or "", estudiante.nombre or ""] if part.strip())

    @staticmethod
    def normalized_text(value):
        text = unicodedata.normalize("NFKD", str(value or "").casefold())
        return "".join(character for character in text if not unicodedata.combining(character))

    def student_row(self, ficha, asignacion=None):
        estudiante = ficha.estudiante
        representante = ficha.representante or ficha.cliente
        display_name = self.student_display_name(estudiante)
        search_values = [display_name]
        search_values.extend(getattr(estudiante, field, "") for field in self.STUDENT_SEARCH_FIELDS)
        search_values.extend(getattr(ficha, field, "") for field in self.FICHA_SEARCH_FIELDS)
        search_values.extend(
            [
                getattr(ficha.curso, "nombre", ""),
                getattr(ficha.aula, "nombre", ""),
                getattr(ficha.periodo_academico, "nombre", ""),
                getattr(representante, "nombre", ""),
                getattr(representante, "apellido", ""),
                getattr(representante, "identificacion", ""),
                getattr(representante, "telefono", ""),
                getattr(representante, "telefono_celular", ""),
                getattr(representante, "email", ""),
                "activo" if estudiante.activo else "inactivo",
                "ibarra" if estudiante.es_de_ibarra else "fuera de ibarra",
                getattr(asignacion, "estado", ""),
            ]
        )
        return {
            "ficha": ficha,
            "asignacion": asignacion,
            "display_name": display_name,
            "sort_key": self.normalized_text(display_name),
            "search_text": self.normalized_text(" ".join(str(value) for value in search_values if value not in (None, ""))),
            "active": estudiante.activo,
            "ibarra": estudiante.es_de_ibarra,
        }

    def student_rows(self, fichas_or_assignments, assigned=False):
        rows = [
            self.student_row(item.ficha_inscripcion, asignacion=item) if assigned else self.student_row(item)
            for item in fichas_or_assignments
        ]
        return sorted(rows, key=lambda row: (row["sort_key"], row["ficha"].pk))

    def get_selected_group(self):
        grupo_id = self.request.POST.get("grupo") or self.request.GET.get("grupo") or ""
        if grupo_id:
            try:
                return Curso.objects.filter(pk=grupo_id, activo=True).first()
            except (TypeError, ValueError):
                return None
        return (
            Curso.objects.filter(activo=True)
            .annotate(
                has_active_period=Exists(
                    CursoPeriodo.objects.filter(
                        curso_id=OuterRef("pk"),
                        periodo__estado="activo",
                    )
                )
            )
            .order_by("-has_active_period", "nombre")
            .first()
        )

    @staticmethod
    def get_group_period(group):
        return GrupoEstudianteBulkForm.get_group_period(group)

    def redirect_to_group(self, group=None):
        url = reverse_lazy("academico:grupo_estudiantes")
        if group:
            url = f"{url}?{urlencode({'grupo': group.pk})}"
        return redirect(url)

    @staticmethod
    def filter_assignment_period(queryset, period):
        return queryset.filter(periodo=period) if period else queryset.filter(periodo__isnull=True)

    def assign_student_to_group(self, *, ficha, grupo, periodo, fecha_asignacion, user):
        assignment_queryset = GrupoEstudiante.objects.select_for_update().filter(
            ficha_inscripcion=ficha,
        ).order_by("pk")
        assignment_queryset = self.filter_assignment_period(assignment_queryset, periodo)
        active_assignment = assignment_queryset.filter(estado="activo").first()
        if active_assignment and active_assignment.grupo_id == grupo.pk:
            return active_assignment, None

        source_assignment = active_assignment
        if source_assignment is None:
            source_assignment = (
                assignment_queryset.filter(estado__in=("retirado", "trasladado"))
                .exclude(grupo=grupo)
                .order_by("-updated_at", "-pk")
                .first()
            )

        if source_assignment:
            previous_day = fecha_asignacion - timedelta(days=1)
            source_assignment.fecha_fin = max(source_assignment.fecha_asignacion, previous_day)
            source_assignment.estado = "trasladado"
            source_assignment.usuario_updated = user
            source_assignment.save(
                update_fields=["fecha_fin", "estado", "usuario_updated", "updated_at"]
            )

        assignment = GrupoEstudiante(
            ficha_inscripcion=ficha,
            estudiante=ficha.estudiante,
            grupo=grupo,
            periodo=periodo,
            fecha_asignacion=fecha_asignacion,
            estado="activo",
            usuario_updated=user,
        )
        assignment.full_clean()
        assignment.save()

        transfer = None
        if source_assignment and source_assignment.grupo_id != grupo.pk:
            transfer = GrupoEstudianteTraslado(
                asignacion_origen=source_assignment,
                asignacion_destino=assignment,
                fecha_traslado=fecha_asignacion,
                motivo="Cambio de horario o grupo académico.",
                usuario=user,
            )
            transfer.full_clean()
            transfer.save()
        return assignment, transfer

    def handle_assign_students(self, request, selected_group):
        form = GrupoEstudianteBulkForm(request.POST, selected_group=selected_group)
        if form.is_valid():
            grupo = form.cleaned_data["grupo"]
            periodo = form.selected_period
            saved = 0
            with transaction.atomic():
                for ficha in form.cleaned_data["fichas"]:
                    self.assign_student_to_group(
                        ficha=ficha,
                        grupo=grupo,
                        periodo=periodo,
                        fecha_asignacion=form.cleaned_data["fecha_asignacion"],
                        user=request.user,
                    )
                    saved += 1
            if saved:
                messages.success(request, f"{saved} estudiante(s) asignado(s) al grupo.")
            else:
                messages.info(request, "Selecciona al menos un estudiante sin grupo.")
            return self.redirect_to_group(grupo)
        return render(request, self.template_name, self.get_context(selected_group=selected_group, bulk_form=form))

    def handle_sync_students(self, request, selected_group):
        form = GrupoEstudianteBulkForm(request.POST, selected_group=selected_group)
        if form.is_valid():
            grupo = form.cleaned_data["grupo"]
            periodo = form.selected_period
            assignments_to_remove = GrupoEstudiante.objects.filter(
                pk__in=request.POST.getlist("asignaciones_remover"),
                grupo=grupo,
                estado="activo",
            )
            if periodo:
                assignments_to_remove = assignments_to_remove.filter(periodo=periodo)
            else:
                assignments_to_remove = assignments_to_remove.filter(periodo__isnull=True)
            removed = assignments_to_remove.count()
            saved = 0
            with transaction.atomic():
                assignments_to_remove.update(
                    estado="retirado",
                    fecha_fin=timezone.localdate(),
                    usuario_updated=request.user,
                    updated_at=timezone.now(),
                )
                for ficha in form.cleaned_data["fichas"]:
                    self.assign_student_to_group(
                        ficha=ficha,
                        grupo=grupo,
                        periodo=periodo,
                        fecha_asignacion=form.cleaned_data["fecha_asignacion"],
                        user=request.user,
                    )
                    saved += 1
            if saved or removed:
                messages.success(
                    request,
                    f"Grupo actualizado: {saved} asignado(s) a todas sus clases, {removed} removido(s).",
                )
            else:
                messages.info(request, "No hubo cambios para guardar.")
            return self.redirect_to_group(grupo)
        return render(request, self.template_name, self.get_context(selected_group=selected_group, bulk_form=form))

    def handle_move_student(self, request, selected_group):
        form = ClaseEstudianteMovimientoForm(request.POST, grupo=selected_group)
        if form.is_valid():
            asignacion = form.cleaned_data["asignacion"]
            materia_origen = form.cleaned_data["materia_origen"]
            clase_origen = form.cleaned_data["clase_origen"]
            with transaction.atomic():
                active_movement = ClaseEstudianteMovimiento.objects.filter(
                    asignacion=asignacion,
                    clase_origen__materia_curso=materia_origen,
                    activo=True,
                ).first()
                exact_movement = ClaseEstudianteMovimiento.objects.filter(
                    asignacion=asignacion,
                    clase_origen=clase_origen,
                ).first()
                if active_movement and exact_movement and active_movement.pk != exact_movement.pk:
                    active_movement.activo = False
                    active_movement.usuario_updated = request.user
                    active_movement.save(update_fields=["activo", "usuario_updated", "updated_at"])
                movimiento = exact_movement or active_movement or ClaseEstudianteMovimiento(asignacion=asignacion)
                movimiento.asignacion = asignacion
                movimiento.clase_origen = clase_origen
                movimiento.clase_destino = form.cleaned_data["clase_destino"]
                movimiento.fecha_inicio = form.cleaned_data["fecha_inicio"]
                movimiento.motivo = form.cleaned_data.get("motivo") or ""
                movimiento.usuario_updated = request.user
                movimiento.activo = True
                movimiento.full_clean()
                movimiento.save()
            messages.success(
                request,
                "Cambio guardado. El estudiante conserva su grupo base y cursara solo esta materia en el horario destino.",
            )
            return self.redirect_to_group(movimiento.asignacion.grupo)
        return render(request, self.template_name, self.get_context(selected_group=selected_group, movement_form=form))

    def handle_cancel_move(self, request, selected_group):
        movimiento_id = request.POST.get("movimiento_id")
        movimiento = get_object_or_404(
            ClaseEstudianteMovimiento,
            pk=movimiento_id,
            clase_origen__materia_curso__grupo=selected_group,
        )
        movimiento.activo = False
        movimiento.usuario_updated = request.user
        movimiento.save(update_fields=["activo", "usuario_updated", "updated_at"])
        messages.success(request, "Movimiento anulado correctamente.")
        return self.redirect_to_group(selected_group)

    def get_context(self, selected_group=None, bulk_form=None, movement_form=None):
        cursos = list(
            Curso.objects.filter(activo=True)
            .annotate(total_estudiantes=Count(
                "estudiantes_asignados",
                filter=Q(
                    estudiantes_asignados__estado__in=("activo", "finalizado"),
                    estudiantes_asignados__estudiante__activo=True,
                ),
                distinct=True,
            ))
            .order_by("nombre")
        )
        if selected_group is None and cursos:
            selected_group = cursos[0]
        selected_group_id = selected_group.pk if selected_group else None
        selected_period = self.get_group_period(selected_group)
        q = ""
        asignaciones = GrupoEstudiante.objects.select_related(
            "ficha_inscripcion",
            "estudiante",
            "grupo",
        ).filter(
            grupo=selected_group,
            estado="finalizado" if selected_period and selected_period.estado == "cerrado" else "activo",
            estudiante__activo=True,
        ) if selected_group else GrupoEstudiante.objects.none()
        if selected_period:
            asignaciones = asignaciones.filter(periodo=selected_period)
        asignaciones = list(asignaciones.select_related(
            "ficha_inscripcion__curso",
            "ficha_inscripcion__aula",
            "ficha_inscripcion__periodo_academico",
            "ficha_inscripcion__representante",
            "ficha_inscripcion__cliente",
        ))
        bulk_form = bulk_form or GrupoEstudianteBulkForm(selected_group=selected_group)
        available_fichas = list(bulk_form.fields["fichas"].queryset.select_related(
            "curso",
            "aula",
            "periodo_academico",
            "representante",
            "cliente",
        ))
        available_students = self.student_rows(available_fichas)
        assigned_students = self.student_rows(asignaciones, assigned=True)
        clases = list(self.get_group_classes(selected_group))
        movement_materia_cursos = list(self.get_movement_materia_cursos(selected_group))
        movimientos = self.get_group_movements(selected_group)
        traslados = self.get_group_transfers(selected_group)
        return {
            "title": "Estudiantes por grupo",
            "group_tabs": self.get_group_tabs(cursos, selected_group, q),
            "selected_group": selected_group,
            "selected_group_id": selected_group_id,
            "selected_period": selected_period,
            "asignaciones": asignaciones,
            "available_fichas": available_fichas,
            "available_students": available_students,
            "assigned_students": assigned_students,
            "clases": clases,
            "movement_materia_cursos": movement_materia_cursos,
            "movimientos": movimientos,
            "traslados": traslados,
            "bulk_form": bulk_form,
            "movement_form": movement_form or ClaseEstudianteMovimientoForm(grupo=selected_group),
            "movement_materia_map_json": json.dumps(self.get_movement_materia_map(movement_materia_cursos)),
            "can_manage": self.can_manage(self.request.user),
            "can_deactivate_students": self.request.user.has_perm("core.deactivate_student"),
            "can_manage_selected_group": self.can_manage(self.request.user) and not (
                selected_period and selected_period.estado == "cerrado"
            ),
            "q": q,
            "stats": self.get_stats(selected_group, selected_period, len(available_fichas)),
        }

    def get_group_tabs(self, cursos, selected_group, q=""):
        base_url = reverse_lazy("academico:grupo_estudiantes")
        tabs = []
        for curso in cursos:
            params = {"grupo": curso.pk}
            if q:
                params["q"] = q
            tabs.append(
                {
                    "grupo": curso,
                    "url": f"{base_url}?{urlencode(params)}",
                    "is_active": bool(selected_group and curso.pk == selected_group.pk),
                    "total_estudiantes": curso.total_estudiantes,
                }
            )
        return tabs

    def get_group_classes(self, selected_group):
        if not selected_group:
            return Clase.objects.none()
        return (
            Clase.objects.select_related(
                "materia_curso__materia",
                "materia_curso__grupo",
                "horario_aula_curso__aula_curso__aula",
                "horario_aula_curso__horario_dia__horario",
            )
            .filter(materia_curso__grupo=selected_group)
            .order_by("fecha", "materia_curso__materia__nombre", "horario_aula_curso__horario_dia__horario__hora_inicio")
        )

    def get_movement_materia_cursos(self, selected_group):
        if not selected_group:
            return []
        materias = MateriaCurso.objects.filter(grupo=selected_group).values_list("materia_id", flat=True)
        return (
            MateriaCurso.objects.select_related("materia", "grupo")
            .filter(
                Q(grupo=selected_group) | Q(materia_id__in=materias),
            )
            .filter(clases__isnull=False)
            .distinct()
            .order_by("materia__nombre", "grupo__nombre")
        )

    def get_movement_materia_map(self, materias_curso):
        return {
            str(materia_curso.pk): {
                "materiaId": materia_curso.materia_id,
                "grupoId": materia_curso.grupo_id,
            }
            for materia_curso in materias_curso
        }

    def get_group_movements(self, selected_group):
        if not selected_group:
            return ClaseEstudianteMovimiento.objects.none()
        return (
            ClaseEstudianteMovimiento.objects.select_related(
                "asignacion__estudiante",
                "clase_origen__materia_curso__materia",
                "clase_origen__materia_curso__grupo",
                "clase_origen__horario_aula_curso__aula_curso__aula",
                "clase_origen__horario_aula_curso__horario_dia__horario",
                "clase_destino__materia_curso__grupo",
                "clase_destino__materia_curso__materia",
                "clase_destino__horario_aula_curso__aula_curso__aula",
                "clase_destino__horario_aula_curso__horario_dia__horario",
            )
            .filter(
                clase_origen__materia_curso__grupo=selected_group,
                asignacion__estudiante__activo=True,
            )
            .order_by("-fecha_inicio", "-created_at")[:20]
        )

    def get_group_transfers(self, selected_group):
        if not selected_group:
            return GrupoEstudianteTraslado.objects.none()
        return (
            GrupoEstudianteTraslado.objects.select_related(
                "asignacion_origen__estudiante",
                "asignacion_origen__grupo",
                "asignacion_destino__grupo",
                "usuario",
            )
            .filter(
                Q(asignacion_origen__grupo=selected_group)
                | Q(asignacion_destino__grupo=selected_group)
            )
            .order_by("-fecha_traslado", "-created_at")[:20]
        )

    def get_stats(self, selected_group, selected_period=None, available_count=0):
        if not selected_group:
            return {"asignados": 0, "sin_grupo": 0, "clases": 0, "movimientos": 0}
        assignment_filter = Q(
            grupo=selected_group,
            estado="finalizado" if selected_period and selected_period.estado == "cerrado" else "activo",
            estudiante__activo=True,
        )
        if selected_period:
            assignment_filter &= Q(periodo=selected_period)
        return {
            "asignados": GrupoEstudiante.objects.filter(assignment_filter).count(),
            "sin_grupo": available_count,
            "clases": Clase.objects.filter(materia_curso__grupo=selected_group).count(),
            "movimientos": ClaseEstudianteMovimiento.objects.filter(
                clase_origen__materia_curso__grupo=selected_group,
                activo=True,
                asignacion__estudiante__activo=True,
            ).count(),
        }


class PlanificacionDocenteAsignadorView(LoginRequiredMixin, PermissionRequiredMixin, View):
    permission_required = "academico.view_profesormateriacurso"
    template_name = "academico/planificacion_docente.html"

    def get(self, request, *args, **kwargs):
        docente = self.get_docente()
        base_form = PlanificacionDocenteBaseForm(initial={"docente": docente})
        formset = self.get_formset(docente=docente)
        return render(request, self.template_name, self.get_context(base_form, formset, docente))

    def post(self, request, *args, **kwargs):
        if not (
            request.user.has_perm("academico.add_profesormateriacurso")
            or request.user.has_perm("academico.change_profesormateriacurso")
            or request.user.is_superuser
        ):
            return self.handle_no_permission()

        base_form = PlanificacionDocenteBaseForm(request.POST)
        docente = None
        if base_form.is_valid():
            docente = base_form.cleaned_data["docente"]
        formset = PlanificacionDocenteFormSet(request.POST, form_kwargs={"docente": docente})

        if base_form.is_valid() and formset.is_valid():
            rows = []
            materia_ids = set()
            duplicate = False
            for form in formset:
                if form.cleaned_data.get("DELETE") or not form.has_assignment_data():
                    continue
                materia_curso = form.cleaned_data["materia_curso"]
                if materia_curso.pk in materia_ids:
                    form.add_error("materia_curso", "Esta materia ya esta repetida en el formulario.")
                    duplicate = True
                    continue
                materia_ids.add(materia_curso.pk)
                rows.append(materia_curso)

            if not duplicate:
                with transaction.atomic():
                    removed_assignments = list(
                        ProfesorMateriaCurso.objects.select_for_update()
                        .select_related("materia_curso__grupo", "materia_curso__materia")
                        .filter(partner=docente, auto_generada_por_clases=False)
                        .exclude(materia_curso_id__in=materia_ids)
                    )
                    locked_removed = [
                        item
                        for item in removed_assignments
                        if locked_inherited_classes_queryset(item.materia_curso).exists()
                    ]
                    if locked_removed:
                        materias = ", ".join(
                            f"{item.materia_curso.grupo} - {item.materia_curso.materia}"
                            for item in locked_removed
                        )
                        messages.error(
                            request,
                            "No se puede quitar el docente porque hay clases con planificacion enviada o aprobada: "
                            f"{materias}.",
                        )
                        return render(request, self.template_name, self.get_context(base_form, formset, docente))
                    ProfesorMateriaCurso.objects.filter(
                        partner=docente,
                        auto_generada_por_clases=False,
                    ).exclude(materia_curso_id__in=materia_ids).delete()
                    for materia_curso in rows:
                        profesor_materia_curso, _ = ProfesorMateriaCurso.objects.get_or_create(
                            partner=docente,
                            materia_curso=materia_curso,
                        )
                        if profesor_materia_curso.auto_generada_por_clases:
                            profesor_materia_curso.auto_generada_por_clases = False
                            profesor_materia_curso.save(update_fields=["auto_generada_por_clases"])
                        sync_planificaciones_tema_for_profesor(profesor_materia_curso)
                messages.success(request, "Planificacion docente guardada correctamente.")
                return redirect("academico:planificacion_docente")

        return render(request, self.template_name, self.get_context(base_form, formset, docente))

    def get_docente(self):
        docente_id = self.kwargs.get("docente_pk") or self.request.GET.get("docente")
        if not docente_id:
            return None
        return get_object_or_404(Partner, pk=docente_id, es_docente=True, activo=True)

    def get_formset(self, docente=None):
        initial = []
        if docente:
            initial = [
                {
                    "grupo": item.materia_curso.grupo,
                    "materia_curso": item.materia_curso,
                }
                for item in ProfesorMateriaCurso.objects.select_related(
                    "materia_curso__grupo",
                    "materia_curso__materia",
                )
                .filter(partner=docente, auto_generada_por_clases=False)
                .order_by("materia_curso__grupo__nombre", "materia_curso__materia__nombre")
            ]
        if not initial:
            initial = [{}]
        return PlanificacionDocenteFormSet(initial=initial, form_kwargs={"docente": docente})

    def get_context(self, base_form, formset, docente):
        materia_options = [
            {
                "id": item.pk,
                "grupo_id": item.grupo_id,
                "nombre": item.materia.nombre,
            }
            for item in MateriaCurso.objects.select_related("materia", "grupo").order_by("grupo__nombre", "materia__nombre")
        ]
        return {
            "title": "Planificacion docente",
            "base_form": base_form,
            "formset": formset,
            "selected_docente": docente,
            "materia_options_json": json.dumps(materia_options),
            "list_url": reverse_lazy("academico:planificacion_docente"),
            "assign_url": reverse_lazy("academico:planificacion_docente_asignar"),
        }


class TemasAsignadosMixin:
    def temas_restringidos(self):
        user = self.request.user
        return (
            not can_view_all_horarios(user)
            and user.has_perm("academico.restrict_to_assigned_materiatema")
        )

    def get_materias_curso_permitidas(self):
        queryset = MateriaCurso.objects.all()
        if self.temas_restringidos():
            docente = getattr(self.request.user, "partner", None)
            if not docente:
                return queryset.none()
            queryset = queryset.filter(profesor_materia_cursos__partner=docente).distinct()
        return queryset

    def get_materias_permitidas(self):
        queryset = Materia.objects.order_by("nombre")
        if self.temas_restringidos():
            queryset = queryset.filter(pk__in=self.get_materias_curso_permitidas().values("materia_id"))
        return queryset


class CoordinacionPlanificacionListView(TemasAsignadosMixin, CoordinacionRequiredMixin, View):
    permission_required = "academico.view_tema"
    template_name = "academico/coordinacion_planificacion_list.html"

    def get(self, request):
        q = request.GET.get("q")
        asignaciones = (
            self.get_materias_curso_permitidas().select_related(
                "materia",
                "grupo",
                "aula_moodle",
            )
            .prefetch_related(
                Prefetch(
                    "profesor_materia_cursos",
                    queryset=ProfesorMateriaCurso.objects.select_related("partner")
                    .filter(auto_generada_por_clases=False)
                    .order_by("partner__nombre"),
                )
            )
            .annotate(total_temas=Count("planificaciones__temas_planificacion", distinct=True))
            .order_by("grupo__nombre", "materia__nombre")
        )
        if q:
            asignaciones = asignaciones.filter(
                Q(materia__nombre__icontains=q)
                | Q(grupo__nombre__icontains=q)
                | Q(
                    profesor_materia_cursos__auto_generada_por_clases=False,
                    profesor_materia_cursos__partner__nombre__icontains=q,
                )
            )
        can_copy_temario = request.user.has_perm("academico.copy_materiatema")
        copy_source_materias = (
            Materia.objects.annotate(temas_total=Count("temas_base", distinct=True))
            .filter(temas_total__gt=0)
            .order_by("nombre")
            if can_copy_temario
            else Materia.objects.none()
        )
        copy_target_materias = (
            self.get_materias_permitidas().order_by("nombre")
            if can_copy_temario
            else Materia.objects.none()
        )
        return render(
            request,
            self.template_name,
            {
                "title": "Temas y subtemas",
                "asignaciones": asignaciones,
                "moodle_bulk_items": self.get_materias_curso_permitidas()
                .select_related("materia", "grupo")
                .order_by("grupo__nombre", "materia__nombre"),
                "copy_source_materias": copy_source_materias,
                "copy_target_materias": copy_target_materias,
            },
        )


class CoordinacionCopiarTemarioView(TemasAsignadosMixin, CoordinacionRequiredMixin, View):
    permission_required = "academico.copy_materiatema"
    template_name = "academico/coordinacion_copiar_temario_confirmar.html"

    def get_selected_materias(self, params):
        origen_id = params.get("materia_origen")
        destino_id = params.get("materia_destino")
        modo = params.get("modo") or "agregar"
        if modo not in {"agregar", "reemplazar"}:
            modo = "agregar"

        materia_origen = Materia.objects.filter(pk=origen_id).first() if origen_id and origen_id.isdigit() else None
        materia_destino = (
            self.get_materias_permitidas().filter(pk=destino_id).first()
            if destino_id and destino_id.isdigit()
            else None
        )
        return materia_origen, materia_destino, modo

    def has_assigned_plannings(self, materia_destino):
        return Clase.objects.filter(
            materia_curso__materia=materia_destino
        ).filter(
            Q(tema__isnull=False)
            | Q(subtema__isnull=False)
            | Q(clase_temas__isnull=False)
            | Q(clase_subtemas__isnull=False)
            | ~Q(estado_planificacion="pendiente")
        ).exists()

    def get_in_use_base_ids(self, materia_destino):
        planned_classes = Clase.objects.filter(materia_curso__materia=materia_destino)
        tema_ids = set()
        subtema_ids = set()

        tema_ids.update(
            planned_classes.filter(tema__materia_tema_id__isnull=False).values_list(
                "tema__materia_tema_id", flat=True
            )
        )
        tema_ids.update(
            planned_classes.filter(clase_temas__tema__materia_tema_id__isnull=False).values_list(
                "clase_temas__tema__materia_tema_id", flat=True
            )
        )
        subtema_ids.update(
            planned_classes.filter(subtema__materia_subtema_id__isnull=False).values_list(
                "subtema__materia_subtema_id", flat=True
            )
        )
        subtema_ids.update(
            planned_classes.filter(clase_subtemas__subtema__materia_subtema_id__isnull=False).values_list(
                "clase_subtemas__subtema__materia_subtema_id", flat=True
            )
        )
        return tema_ids, subtema_ids

    def build_preview_context(self, materia_origen, materia_destino, modo):
        temas_origen = list(
            MateriaTema.objects.filter(materia=materia_origen)
            .prefetch_related("subtemas_base")
            .order_by("orden", "nombre")
        )
        temas_destino = list(
            MateriaTema.objects.filter(materia=materia_destino)
            .prefetch_related("subtemas_base")
            .order_by("orden", "nombre")
        )
        in_use_tema_ids, in_use_subtema_ids = self.get_in_use_base_ids(materia_destino)
        origen_by_name = {item.nombre.strip().lower(): item for item in temas_origen}
        destino_by_name = {item.nombre.strip().lower(): item for item in temas_destino}
        destino_subtemas_by_tema = {
            item.nombre.strip().lower(): {sub.nombre.strip().lower() for sub in item.subtemas_base.all()}
            for item in temas_destino
        }

        destino_temas_preview = []
        for item in temas_destino:
            key = item.nombre.strip().lower()
            tema_in_use = item.pk in in_use_tema_ids
            if modo == "reemplazar" and not tema_in_use:
                action = "replace"
            elif key in origen_by_name:
                action = "merge"
            else:
                action = "keep"
            subtemas_list = []
            for sub in item.subtemas_base.order_by("orden", "nombre"):
                sub_in_use = sub.pk in in_use_subtema_ids
                subtemas_list.append(
                    {
                        "id": sub.pk,
                        "nombre": sub.nombre,
                        "in_use": sub_in_use,
                        "checked": True if modo != "reemplazar" or sub_in_use else False,
                    }
                )
            destino_temas_preview.append(
                {
                    "id": item.pk,
                    "orden": item.orden,
                    "nombre": item.nombre,
                    "action": action,
                    "in_use": tema_in_use,
                    "checked": True if modo != "reemplazar" or tema_in_use else False,
                    "subtemas": subtemas_list,
                }
            )

        origen_temas_preview = []
        new_temas_count = 0
        new_subtemas_count = 0
        for item in temas_origen:
            key = item.nombre.strip().lower()
            is_new_tema = modo == "reemplazar" or key not in destino_by_name
            if is_new_tema:
                new_temas_count += 1
            existing_subs = set() if modo == "reemplazar" else destino_subtemas_by_tema.get(key, set())
            subtemas_preview = []
            tema_new_subs = 0
            for sub in item.subtemas_base.order_by("orden", "nombre"):
                is_new_sub = modo == "reemplazar" or sub.nombre.strip().lower() not in existing_subs
                if is_new_sub:
                    tema_new_subs += 1
                    new_subtemas_count += 1
                subtemas_preview.append(
                    {
                        "id": sub.pk,
                        "nombre": sub.nombre,
                        "is_new": is_new_sub,
                    }
                )
            origen_temas_preview.append(
                {
                    "id": item.pk,
                    "orden": item.orden,
                    "nombre": item.nombre,
                    "is_new": is_new_tema,
                    "new_subtemas_count": tema_new_subs,
                    "subtemas": subtemas_preview,
                }
            )

        target_materia_cursos = (
            MateriaCurso.objects.select_related("materia", "grupo")
            .prefetch_related(
                Prefetch(
                    "grupo__aula_cursos",
                    queryset=AulaCurso.objects.select_related("aula").order_by("aula__nombre"),
                ),
                Prefetch(
                    "profesor_materia_cursos",
                    queryset=ProfesorMateriaCurso.objects.select_related("partner")
                    .filter(auto_generada_por_clases=False)
                    .order_by("partner__nombre"),
                ),
            )
            .annotate(temas_total=Count("planificaciones__temas_planificacion", distinct=True))
            .filter(materia=materia_destino)
            .order_by("grupo__nombre")
        )
        affected_groups = []
        for mc in target_materia_cursos:
            aulas = sorted({ac.aula.nombre for ac in mc.grupo.aula_cursos.all() if ac.aula_id})
            docentes = [pmc.partner.nombre_completo() for pmc in mc.profesor_materia_cursos.all()]
            affected_groups.append(
                {
                    "grupo_nombre": mc.grupo.nombre,
                    "aulas_label": ", ".join(aulas) or "Sin aula asignada",
                    "docentes_label": ", ".join(docentes) or "Sin docente asignado",
                    "temas_count": mc.temas_total,
                }
            )

        replace_blocked = modo == "reemplazar" and self.has_assigned_plannings(materia_destino)
        return {
            "title": "Confirmar copia de temario",
            "materia_origen": materia_origen,
            "materia_destino": materia_destino,
            "modo": modo,
            "replace_blocked": replace_blocked,
            "destino_temas_preview": destino_temas_preview,
            "origen_temas_preview": origen_temas_preview,
            "affected_groups": affected_groups,
            "summary": {
                "new_temas_count": new_temas_count,
                "new_subtemas_count": new_subtemas_count,
            },
        }

    def get(self, request, *args, **kwargs):
        materia_origen, materia_destino, modo = self.get_selected_materias(request.GET)
        if not materia_origen or not materia_destino:
            messages.error(request, "Selecciona una materia de origen y una materia de destino válidas.")
            return redirect("academico:coordinacion_planificacion_list")
        if materia_origen.pk == materia_destino.pk:
            messages.error(request, "La materia de origen y la de destino deben ser diferentes.")
            return redirect("academico:coordinacion_planificacion_list")
        if not MateriaTema.objects.filter(materia=materia_origen).exists():
            messages.error(request, f"La materia {materia_origen} no tiene temas registrados para copiar.")
            return redirect("academico:coordinacion_planificacion_list")
        return render(request, self.template_name, self.build_preview_context(materia_origen, materia_destino, modo))

    def post(self, request, *args, **kwargs):
        materia_origen, materia_destino, modo = self.get_selected_materias(request.POST)
        if not materia_origen or not materia_destino:
            messages.error(request, "Selecciona una materia de origen y una materia de destino válidas.")
            return redirect("academico:coordinacion_planificacion_list")
        if materia_origen.pk == materia_destino.pk:
            messages.error(request, "La materia de origen y la de destino deben ser diferentes.")
            return redirect("academico:coordinacion_planificacion_list")

        temas_origen = list(
            MateriaTema.objects.filter(materia=materia_origen)
            .prefetch_related("subtemas_base")
            .order_by("orden", "nombre")
        )
        if not temas_origen:
            messages.error(request, f"La materia {materia_origen} no tiene temas registrados para copiar.")
            return redirect("academico:coordinacion_planificacion_list")

        selection_submitted = request.POST.get("selection_submitted") == "1"
        keep_tema_ids = {
            int(val) for val in request.POST.getlist("keep_tema_ids") if str(val).isdigit()
        }
        keep_subtema_ids = {
            int(val) for val in request.POST.getlist("keep_subtema_ids") if str(val).isdigit()
        }
        copy_tema_ids = {
            int(val) for val in request.POST.getlist("copy_tema_ids") if str(val).isdigit()
        }
        copy_subtema_ids = {
            int(val) for val in request.POST.getlist("copy_subtema_ids") if str(val).isdigit()
        }

        temas_copiados = 0
        subtemas_copiados = 0
        temas_eliminados = 0
        with transaction.atomic():
            if selection_submitted:
                in_use_tema_ids, in_use_subtema_ids = self.get_in_use_base_ids(materia_destino)
                protected_tema_ids = keep_tema_ids | in_use_tema_ids
                temas_a_borrar = MateriaTema.objects.filter(materia=materia_destino).exclude(
                    pk__in=protected_tema_ids
                )
                temas_eliminados = temas_a_borrar.count()
                temas_a_borrar.delete()

                for tema_restante in MateriaTema.objects.filter(materia=materia_destino):
                    protected_sub_ids = keep_subtema_ids | in_use_subtema_ids
                    tema_restante.subtemas_base.exclude(pk__in=protected_sub_ids).delete()

                next_tema_order = (
                    MateriaTema.objects.filter(materia=materia_destino).aggregate(max_order=Max("orden"))["max_order"]
                    or 0
                ) + 1
            elif modo == "reemplazar":
                if self.has_assigned_plannings(materia_destino):
                    messages.error(
                        request,
                        (
                            f"No se puede reemplazar el temario de {materia_destino} porque ya tiene "
                            "planificaciones o clases asignadas. Usa el modo 'Agregar' para conservarlas."
                        ),
                    )
                    return redirect("academico:coordinacion_planificacion_list")
                temas_eliminados = MateriaTema.objects.filter(materia=materia_destino).count()
                MateriaTema.objects.filter(materia=materia_destino).delete()
                next_tema_order = 1
            else:
                next_tema_order = (
                    MateriaTema.objects.filter(materia=materia_destino).aggregate(max_order=Max("orden"))["max_order"]
                    or 0
                ) + 1

            for tema_origen in temas_origen:
                subtemas_origen = list(tema_origen.subtemas_base.order_by("orden", "nombre"))
                if selection_submitted:
                    selected_subtemas = [sub for sub in subtemas_origen if sub.pk in copy_subtema_ids]
                    if tema_origen.pk not in copy_tema_ids and not selected_subtemas:
                        continue
                else:
                    selected_subtemas = subtemas_origen

                tema_destino = MateriaTema.objects.filter(
                    materia=materia_destino,
                    nombre__iexact=tema_origen.nombre,
                ).first()
                if tema_destino is None:
                    tema_destino = MateriaTema.objects.create(
                        materia=materia_destino,
                        nombre=tema_origen.nombre,
                        detalle=tema_origen.detalle,
                        orden=next_tema_order,
                    )
                    next_tema_order += 1
                    temas_copiados += 1
                    next_subtema_order = 1
                else:
                    if not tema_destino.detalle and tema_origen.detalle:
                        tema_destino.detalle = tema_origen.detalle
                        tema_destino.save(update_fields=["detalle"])
                    next_subtema_order = (
                        tema_destino.subtemas_base.aggregate(max_order=Max("orden"))["max_order"] or 0
                    ) + 1

                for subtema_origen in selected_subtemas:
                    if tema_destino.subtemas_base.filter(nombre__iexact=subtema_origen.nombre).exists():
                        continue
                    MateriaSubtema.objects.create(
                        tema=tema_destino,
                        nombre=subtema_origen.nombre,
                        descripcion=subtema_origen.descripcion,
                        orden=next_subtema_order,
                    )
                    next_subtema_order += 1
                    subtemas_copiados += 1

            target_materia_cursos = list(
                MateriaCurso.objects.select_related("materia", "grupo")
                .filter(materia=materia_destino)
                .order_by("grupo__nombre")
            )
            for target_materia_curso in target_materia_cursos:
                sync_materia_temas_to_materia_curso(target_materia_curso)

        messages.success(
            request,
            (
                f"Temario actualizado en {materia_destino}: "
                f"{temas_copiados} tema(s) y {subtemas_copiados} subtema(s) agregado(s), "
                f"{temas_eliminados} tema(s) antiguo(s) eliminado(s), "
                f"aplicado en {len(target_materia_cursos)} grupo(s)."
            ),
        )
        return redirect("academico:coordinacion_planificacion_list")


class MoodleAccesosExcelView(TemasAsignadosMixin, CoordinacionRequiredMixin, View):
    permission_required = "academico.exportar_moodlecuenta"

    def get(self, request, *args, **kwargs):
        from .moodle import MoodleError
        from .moodle_exports import access_workbook
        materia_curso = get_object_or_404(self.get_materias_curso_permitidas(), pk=kwargs["materia_curso_pk"])
        try:
            content = access_workbook(materia_curso)
        except MoodleError as exc:
            messages.error(request, str(exc))
            return redirect("academico:coordinacion_planificacion_list")
        response = HttpResponse(content, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        response["Content-Disposition"] = f'attachment; filename="accesos_moodle_{materia_curso.pk}.xlsx"'
        response["Cache-Control"] = "no-store, private"
        response["X-Content-Type-Options"] = "nosniff"
        return response


@method_decorator(sensitive_post_parameters("token", "clave_inicial"), name="dispatch")
class MoodleConfiguracionView(LoginRequiredMixin, UserPassesTestMixin, View):
    template_name = "academico/moodle_configuracion.html"

    def test_func(self):
        user = self.request.user
        return user.is_superuser or user.groups.filter(name="Administrador").exists()

    def get_configuracion(self):
        return MoodleConfiguracion.objects.first() or MoodleConfiguracion()

    def render_form(self, form):
        configuracion = form.instance
        return render(
            self.request,
            self.template_name,
            {
                "title": "Configuración de Moodle",
                "form": form,
                "configuracion": configuracion,
                "token_configurado": bool(configuracion.token_cifrado),
                "clave_inicial_configurada": bool(
                    configuracion.clave_inicial_cifrada or settings.MOODLE_INITIAL_PASSWORD
                ),
                "clave_inicial_guardada": bool(configuracion.clave_inicial_cifrada),
            },
        )

    def get(self, request, *args, **kwargs):
        return self.render_form(MoodleConfiguracionForm(instance=self.get_configuracion()))

    def post(self, request, *args, **kwargs):
        from .moodle import MoodleClient, MoodleError

        if request.POST.get("action") == "test":
            configuracion = MoodleConfiguracion.objects.first()
            if not configuracion or not configuracion.token_cifrado:
                messages.error(request, "Primero guarda la URL y el token de Moodle.")
                return redirect("academico:moodle_configuracion")
            try:
                client = MoodleClient(configuration=configuracion)
                info = client.site_info()
                missing = client.missing_functions(info)
                site_name = info.get("sitename") or "Moodle"
                release = info.get("release") or "versión no informada"
                result = f"La conexión funciona correctamente con {site_name} ({release})."
                if missing:
                    result += (
                        " El token todavía no tiene todos los permisos necesarios para crear cursos y "
                        "matricular participantes. Pide al administrador de Moodle que complete los permisos "
                        "del servicio web asociado con este token."
                    )
                    messages.warning(request, result)
                else:
                    messages.success(
                        request,
                        result + " El sistema ya puede crear cursos y matricular participantes.",
                    )
                configuracion.ultima_prueba_exitosa = True
            except MoodleError as exc:
                result = str(exc)
                configuracion.ultima_prueba_exitosa = False
                messages.error(request, result)
            configuracion.ultima_prueba = timezone.now()
            configuracion.ultimo_resultado = result[:500]
            configuracion.save(
                update_fields=["ultima_prueba", "ultima_prueba_exitosa", "ultimo_resultado", "updated"]
            )
            return redirect("academico:moodle_configuracion")

        original = MoodleConfiguracion.objects.first()
        original_url = original.base_url if original else ""
        form = MoodleConfiguracionForm(request.POST, instance=original or MoodleConfiguracion())
        if not form.is_valid():
            return self.render_form(form)
        connection_changed = (
            not original
            or form.cleaned_data["base_url"] != original_url
            or bool(form.cleaned_data["token"])
        )
        configuracion = form.save(commit=False)
        configuracion.usuario_updated = request.user
        if connection_changed:
            configuracion.ultima_prueba = None
            configuracion.ultima_prueba_exitosa = None
            configuracion.ultimo_resultado = ""
        configuracion.save()
        messages.success(request, "Configuración de Moodle guardada. Ya puedes probar la conexión.")
        return redirect("academico:moodle_configuracion")


class CoordinacionMoodleCursoView(TemasAsignadosMixin, CoordinacionRequiredMixin, View):
    permission_required = "academico.crear_moodlecurso"
    template_name = "academico/moodle_curso_confirmar.html"

    def get_materia_curso(self):
        return get_object_or_404(self.get_materias_curso_permitidas().select_related("materia", "grupo"),
                                 pk=self.kwargs["materia_curso_pk"])

    def get(self, request, *args, **kwargs):
        from .moodle_courses import course_data
        materia_curso = self.get_materia_curso()
        data = course_data(materia_curso)
        participantes = data["docentes"] + data["alumnos"]
        configuracion = MoodleConfiguracion.objects.first()
        sitio = configuracion.base_url if configuracion else ""
        cuentas = {}
        if sitio:
            cuentas = {
                cuenta.persona_id: cuenta
                for cuenta in MoodleCuenta.objects.filter(
                    persona_id__in=[persona.pk for persona in participantes],
                    sitio=sitio,
                )
            }
        data["docente_rows"] = [
            {"persona": persona, "cuenta": cuentas.get(persona.pk)} for persona in data["docentes"]
        ]
        data["alumno_rows"] = [
            {"persona": persona, "cuenta": cuentas.get(persona.pk)} for persona in data["alumnos"]
        ]
        return render(request, self.template_name, {"materia_curso": materia_curso, **data})

    def post(self, request, *args, **kwargs):
        from .moodle import MoodleError
        from .moodle_courses import (
            MOODLE_SYNC_STEPS,
            course_data,
            create_moodle_course,
            participant_roles,
            sync_moodle_course_step,
        )
        materia_curso = self.get_materia_curso()
        json_response = request.headers.get("X-Requested-With") == "XMLHttpRequest"
        requested_step = request.POST.get("step", "")
        try:
            if json_response:
                result = sync_moodle_course_step(materia_curso, requested_step)
                enlace = result["link"]
            else:
                enlace = create_moodle_course(materia_curso)
        except MoodleError as exc:
            if json_response:
                enlace = MoodleCurso.objects.filter(materia_curso=materia_curso).first()
                aula_guardada = bool(enlace and enlace.curso_id)
                if aula_guardada:
                    participantes = set(participant_roles(course_data(materia_curso)))
                    confirmadas = enlace.matriculas.filter(
                        cuenta__persona_id__in=participantes,
                        confirmada=True,
                    ).count()
                    avance = (
                        f"El aula ya está guardada en Moodle y hay {confirmadas} de "
                        f"{len(participantes)} matrícula(s) actual(es) confirmada(s). "
                        "El siguiente intento continuará desde ese punto."
                    )
                else:
                    avance = "Todavía no se confirmó el aula en Moodle; el siguiente intento volverá a comprobarla."
                return JsonResponse(
                    {
                        "ok": False,
                        "message": str(exc),
                        "retryable": exc.retryable,
                        "progress": avance,
                        "step": requested_step,
                    },
                    status=503 if exc.retryable else 400,
                )
            messages.error(request, str(exc))
            return redirect("academico:coordinacion_moodle_curso", materia_curso_pk=materia_curso.pk)
        if json_response:
            step_names = [name for name, _label in MOODLE_SYNC_STEPS]
            completed_steps = step_names.index(requested_step) + 1
            next_step = step_names[completed_steps] if completed_steps < len(step_names) else None
            return JsonResponse(
                {
                    "ok": True,
                    "complete": next_step is None,
                    "step": requested_step,
                    "completed_steps": completed_steps,
                    "total_steps": len(step_names),
                    "next_step": next_step,
                    "message": result["detail"],
                    "course_url": enlace.url,
                }
            )
        messages.success(request, "Curso Moodle, temario y participantes sincronizados.")
        return redirect("academico:coordinacion_planificacion_list")


class CoordinacionMoodleCursoMasivoView(CoordinacionMoodleCursoView):
    """Ejecuta una etapa del recorrido masivo con autorización independiente."""

    permission_required = (
        "academico.crear_moodlecurso",
        "academico.sincronizar_todos_moodlecurso",
    )

    def get(self, request, *args, **kwargs):
        return HttpResponse(status=405)


class CoordinacionPlanificacionEditorView(TemasAsignadosMixin, CoordinacionRequiredMixin, View):
    permission_required = "academico.change_tema"
    template_name = "academico/coordinacion_planificacion_form.html"

    def get_materia_curso(self):
        pk = self.kwargs.get("materia_curso_pk")
        if pk:
            return get_object_or_404(
                self.get_materias_curso_permitidas().select_related("materia", "grupo").prefetch_related(
                    Prefetch(
                        "profesor_materia_cursos",
                        queryset=ProfesorMateriaCurso.objects.select_related("partner")
                        .filter(auto_generada_por_clases=False)
                        .order_by("partner__nombre"),
                    )
                ),
                pk=pk,
            )
        return None

    def get_planificacion(self, materia_curso):
        if not materia_curso:
            return None
        return (
            PlanificacionDocente.objects.filter(materia_curso=materia_curso)
            .order_by("id")
            .first()
        )

    def get_materia(self, materia_curso=None):
        pk = self.kwargs.get("materia_pk")
        if pk:
            return get_object_or_404(self.get_materias_permitidas(), pk=pk)
        if materia_curso:
            return materia_curso.materia
        return None

    def ensure_planificacion(self, materia_curso):
        return ensure_planificacion_docente_for_materia_curso(materia_curso)

    def get(self, request, *args, **kwargs):
        materia_curso = self.get_materia_curso()
        materia = self.get_materia(materia_curso)
        planificacion = self.get_planificacion(materia_curso)
        form = CoordinacionPlanificacionForm(materia=materia, materia_curso=materia_curso, materias=self.get_materias_permitidas())
        formset = CoordinacionTemaFormSet(initial=self.get_tema_initial(materia, planificacion))
        return render(request, self.template_name, self.get_context(form, formset, materia, materia_curso, planificacion))

    def post(self, request, *args, **kwargs):
        materia_curso = self.get_materia_curso()
        materia = self.get_materia(materia_curso)
        form = CoordinacionPlanificacionForm(request.POST, materia=materia, materia_curso=materia_curso, materias=self.get_materias_permitidas())
        formset = CoordinacionTemaFormSet(request.POST)
        form_is_valid = form.is_valid()
        formset_is_valid = formset.is_valid()
        subtemas_are_valid = self.prepare_subtemas_for_redisplay(formset)
        if form_is_valid and formset_is_valid and subtemas_are_valid:
            materia = materia or form.cleaned_data["materia"]
            try:
                with transaction.atomic():
                    self.save_materia_topics(materia, formset)
                    target_materia_cursos = list(
                        MateriaCurso.objects.select_related("materia", "grupo")
                        .filter(materia=materia)
                        .order_by("grupo__nombre")
                    )
                    for target_materia_curso in target_materia_cursos:
                        sync_materia_temas_to_materia_curso(target_materia_curso)
            except IntegrityError:
                form.add_error(
                    None,
                    "No se pudo guardar por una restricción de datos. Nada fue eliminado; revisa los nombres señalados.",
                )
            else:
                if target_materia_cursos:
                    messages.success(request, f"Temas y subtemas guardados y aplicados en {len(target_materia_cursos)} grupo(s).")
                else:
                    messages.success(request, "Temas y subtemas guardados para la materia.")
                return redirect("academico:coordinacion_planificacion_materia_editar", materia_pk=materia.pk)
        return render(request, self.template_name, self.get_context(form, formset, materia, materia_curso, self.get_planificacion(materia_curso)))

    def prepare_subtemas_for_redisplay(self, formset):
        """Conserva los subtemas enviados y señala duplicados antes de tocar la base."""
        all_subtemas_are_valid = True
        if not hasattr(formset, "error_summary"):
            formset.error_summary = []
        for tema_index, tema_form in enumerate(formset.forms):
            submitted_subtemas = self.get_subtemas_from_post(tema_index)
            visible_subtemas = [item for item in submitted_subtemas if not item["delete"]]
            tema_form.initial["subtemas"] = visible_subtemas

            subtemas_by_name = {}
            for subtema_position, subtema in enumerate(visible_subtemas, start=1):
                subtema["errors"] = []
                normalized_name = " ".join(subtema["nombre"].split()).casefold()
                if normalized_name:
                    subtemas_by_name.setdefault(normalized_name, []).append((subtema_position, subtema))

            tema_nombre = (
                tema_form.cleaned_data.get("nombre")
                if hasattr(tema_form, "cleaned_data")
                else tema_form.data.get(tema_form.add_prefix("nombre"), "")
            ) or f"Tema {tema_index + 1}"
            for repeated_subtemas in subtemas_by_name.values():
                if len(repeated_subtemas) < 2:
                    continue
                all_subtemas_are_valid = False
                positions = " y ".join(str(index) for index, _item in repeated_subtemas)
                repeated_name = repeated_subtemas[0][1]["nombre"]
                message = (
                    f'El subtema "{repeated_name}" está repetido en las posiciones {positions} '
                    f'del tema "{tema_nombre}".'
                )
                formset.error_summary.append(message)
                for _index, subtema in repeated_subtemas:
                    subtema["errors"].append(message)

        return all_subtemas_are_valid

    def save_materia_topics(self, materia, formset):
        kept_tema_ids = set()
        active_tema_ids = {
            int(tema_form.cleaned_data["tema_id"])
            for tema_form in formset
            if not tema_form.cleaned_data.get("DELETE")
            and tema_form.has_topic_data()
            and tema_form.cleaned_data.get("tema_id")
            and str(tema_form.cleaned_data.get("tema_id")).isdigit()
        }
        MateriaTema.objects.filter(materia=materia).exclude(pk__in=active_tema_ids).delete()

        for tema_index, tema_form in enumerate(formset):
            if tema_form.cleaned_data.get("DELETE") or not tema_form.has_topic_data():
                continue
            tema_id = tema_form.cleaned_data.get("tema_id")
            tema_nombre = tema_form.cleaned_data["nombre"]
            materia_tema = None
            if tema_id:
                materia_tema = MateriaTema.objects.filter(pk=tema_id, materia=materia).first()
            if materia_tema is None:
                materia_tema = MateriaTema.objects.filter(materia=materia, nombre__iexact=tema_nombre).first()
            if materia_tema is None:
                materia_tema = MateriaTema(materia=materia)
            materia_tema.nombre = tema_nombre
            materia_tema.detalle = tema_form.cleaned_data.get("detalle") or None
            materia_tema.orden = len(kept_tema_ids) + 1
            materia_tema.save()
            kept_tema_ids.add(materia_tema.pk)

            submitted_subtemas = self.get_subtemas_from_post(tema_index)
            active_subtema_ids = {
                int(subtema_data["id"])
                for subtema_data in submitted_subtemas
                if not subtema_data["delete"]
                and subtema_data["nombre"]
                and subtema_data["id"]
                and str(subtema_data["id"]).isdigit()
            }
            materia_tema.subtemas_base.exclude(pk__in=active_subtema_ids).delete()

            kept_subtema_ids = set()
            for subtema_order, subtema_data in enumerate(submitted_subtemas, start=1):
                subtema_nombre = subtema_data["nombre"]
                if subtema_data["delete"] or not subtema_nombre:
                    continue
                materia_subtema = None
                if subtema_data["id"]:
                    materia_subtema = materia_tema.subtemas_base.filter(pk=subtema_data["id"]).first()
                if materia_subtema is None:
                    materia_subtema = materia_tema.subtemas_base.filter(nombre__iexact=subtema_nombre).first()
                if materia_subtema is None:
                    materia_subtema = MateriaSubtema(tema=materia_tema)
                materia_subtema.nombre = subtema_nombre
                materia_subtema.descripcion = None
                materia_subtema.orden = subtema_order
                materia_subtema.save()
                kept_subtema_ids.add(materia_subtema.pk)
            materia_tema.subtemas_base.exclude(pk__in=kept_subtema_ids).delete()

        MateriaTema.objects.filter(materia=materia).exclude(pk__in=kept_tema_ids).delete()

    def get_subtemas_from_post(self, tema_index):
        prefix = f"form-{tema_index}-subtemas"
        try:
            total = int(self.request.POST.get(f"{prefix}-TOTAL_FORMS", 0))
        except (TypeError, ValueError):
            total = 0
        subtemas = []
        for index in range(total):
            row_prefix = f"{prefix}-{index}"
            subtemas.append(
                {
                    "id": self.request.POST.get(f"{row_prefix}-id") or "",
                    "nombre": (self.request.POST.get(f"{row_prefix}-nombre") or "").strip(),
                    "delete": self.request.POST.get(f"{row_prefix}-DELETE") == "on",
                }
            )
        return subtemas

    def get_tema_initial(self, materia=None, planificacion=None):
        if materia:
            temas_base = MateriaTema.objects.filter(materia=materia).prefetch_related("subtemas_base").order_by("orden", "nombre")
            if temas_base.exists():
                initial = []
                for tema in temas_base:
                    initial.append(
                        {
                            "tema_id": tema.pk,
                            "nombre": tema.nombre,
                            "detalle": tema.detalle,
                            "orden": tema.orden,
                            "subtemas": [
                                {"id": subtema.pk, "nombre": subtema.nombre}
                                for subtema in tema.subtemas_base.order_by("orden", "nombre")
                            ],
                        }
                    )
                return initial or [{}]
        if not planificacion:
            return [{}]
        initial = []
        temas = planificacion.temas_planificacion.prefetch_related("subtemas_planificacion").order_by("orden", "nombre")
        for tema in temas:
            initial.append(
                {
                    "tema_id": tema.materia_tema_id or "",
                    "nombre": tema.nombre,
                    "detalle": tema.detalle,
                    "orden": tema.orden,
                    "subtemas": [
                        {"id": subtema.materia_subtema_id or "", "nombre": subtema.nombre}
                        for subtema in tema.subtemas_planificacion.order_by("orden", "nombre")
                    ],
                }
            )
        return initial or [{}]

    def get_context(self, form, formset, materia, materia_curso, planificacion):
        docentes = []
        if materia_curso:
            docentes = [
                item.partner
                for item in materia_curso.profesor_materia_cursos.all()
                if not item.auto_generada_por_clases
            ]
        tema_count = 0
        subtema_count = 0
        applied_group_count = 0
        if materia:
            tema_count = MateriaTema.objects.filter(materia=materia).count()
            subtema_count = MateriaSubtema.objects.filter(tema__materia=materia).count()
            applied_group_count = self.get_materias_curso_permitidas().filter(materia=materia).count()
        return {
            "title": "Temas y subtemas",
            "form": form,
            "formset": formset,
            "materia": materia,
            "materia_curso": materia_curso,
            "docentes": docentes,
            "planificacion": planificacion,
            "tema_count": tema_count,
            "subtema_count": subtema_count,
            "applied_group_count": applied_group_count,
            "tema_suggestions": MateriaTema.objects.filter(materia__in=self.get_materias_permitidas()).order_by("nombre").values_list("nombre", flat=True).distinct(),
            "list_url": reverse_lazy("academico:coordinacion_planificacion_list"),
        }


class DocenteHorariosView(LoginRequiredMixin, View):
    template_name = "academico/docente_horarios.html"
    status_filters = (
        {
            "key": "trabajo",
            "label": "Por atender",
            "states": ("pendiente", "rechazada"),
            "icon": "ri-inbox-unarchive-line",
        },
        {
            "key": "revision",
            "label": "En revision",
            "states": ("revision",),
            "icon": "ri-search-eye-line",
        },
        {
            "key": "rechazada",
            "label": "Observadas",
            "states": ("rechazada",),
            "icon": "ri-error-warning-line",
        },
        {
            "key": "aprobada",
            "label": "Aprobadas",
            "states": ("aprobada",),
            "icon": "ri-checkbox-circle-line",
        },
        {
            "key": "todas",
            "label": "Todas",
            "states": None,
            "icon": "ri-calendar-check-line",
        },
    )

    def get(self, request):
        docente = getattr(request.user, "partner", None)
        if not docente or not docente.es_docente:
            return render(
                request,
                self.template_name,
                {
                    "title": "Mis planificaciones",
                    "docente": None,
                    "calendar_events_json": json.dumps([]),
                    "calendar_default_date": timezone.localdate().isoformat(),
                    "has_events": False,
                    "planificacion_stats": self.empty_stats(),
                    "status_tabs": [],
                    "selected_filter": "todas",
                    "selected_filter_label": "",
                    "tema_cards": [],
                    "planificacion_cards": [],
                },
            )

        clases = list(
            Clase.objects.select_related(
                "materia_curso__materia",
                "materia_curso__grupo",
                "docente",
                "subtema",
                "horario_aula_curso__aula_curso__aula",
                "horario_aula_curso__aula_curso__curso",
                "horario_aula_curso__horario_dia__horario",
            )
            .prefetch_related(
                "competencias", "estrategias", "recursos",
                "clase_temas__tema", "clase_subtemas__subtema",
            )
            .filter(docente_responsable_filter(docente))
            .distinct()
            .order_by("fecha", "horario_aula_curso__horario_dia__horario__hora_inicio")
        )
        materias_asignadas = {
            asignacion.materia_curso_id: asignacion.materia_curso
            for asignacion in ProfesorMateriaCurso.objects.select_related(
                "materia_curso__materia", "materia_curso__grupo"
            ).filter(partner=docente)
        }
        for clase in clases:
            materias_asignadas[clase.materia_curso_id] = clase.materia_curso
        grupos = sorted(
            {item.grupo_id: item.grupo for item in materias_asignadas.values()}.values(),
            key=lambda grupo: (grupo.nombre, grupo.pk),
        )
        grupo_id = request.GET.get("grupo")
        selected_grupo = next((grupo for grupo in grupos if str(grupo.pk) == grupo_id), None)
        if selected_grupo is None:
            selected_grupo = grupos[0] if grupos else None
        materias_asignadas = {
            pk: item for pk, item in materias_asignadas.items()
            if selected_grupo and item.grupo_id == selected_grupo.pk
        }
        clases = [clase for clase in clases if clase.materia_curso_id in materias_asignadas]
        stats = self.get_planificacion_stats(clases)
        selected_filter = self.get_selected_filter(request.GET.get("estado"))
        status_tabs = self.get_status_tabs(selected_filter, stats)
        if selected_grupo:
            for tab in status_tabs:
                tab["url"] += f"&grupo={selected_grupo.pk}"
        planificaciones_tema = list(self.get_docente_planificaciones_tema_queryset(docente).filter(
            profesor_materia_curso__materia_curso_id__in=materias_asignadas
        ))
        tema_cards = [
            self.build_tema_card(planificacion_tema, clases)
            for planificacion_tema in planificaciones_tema
        ]
        tema_cards = [
            card
            for card in tema_cards
            if self.topic_matches_filter(card, selected_filter)
        ]
        for card in tema_cards:
            card["visible_classes"] = self.filter_topic_classes(card["classes"], selected_filter)
        materias_con_temas = set(
            Tema.objects.filter(planificacion__materia_curso_id__in=materias_asignadas)
            .values_list("planificacion__materia_curso_id", flat=True)
        )
        materia_cards = [
            {
                "materia": materia_curso.materia,
                "grupo": materia_curso.grupo,
                "has_topics": materia_curso.pk in materias_con_temas,
                "temario_url": reverse_lazy(
                    "academico:coordinacion_planificacion_materia_editar", args=[materia_curso.materia_id]
                ) if request.user.has_perm("academico.change_tema") else None,
                "tema_cards": [
                    card for card in tema_cards
                    if card["planificacion_tema"].profesor_materia_curso.materia_curso_id == materia_curso.pk
                ],
            }
            for materia_curso in sorted(
                materias_asignadas.values(), key=lambda item: (item.grupo.nombre, item.materia.nombre)
            )
        ]
        planificacion_cards = [
            self.build_planificacion_card(clase)
            for clase in self.filter_clases(clases, selected_filter)
        ]
        calendar_events = []
        calendar_default_date = timezone.localdate().isoformat()
        first_clase = clases[0] if clases else None
        if first_clase:
            calendar_default_date = first_clase.fecha.isoformat()

        for clase in clases:
            horario = clase.horario_aula_curso.horario_dia.horario
            materia = clase.materia_curso.materia
            aula = clase.horario_aula_curso.aula_curso.aula
            grupo = clase.materia_curso.grupo
            event_color = materia.color
            calendar_events.append(
                {
                    "id": clase.pk,
                    "title": f"{grupo.nombre} · {aula} · {materia.nombre}",
                    "start": f"{clase.fecha.isoformat()}T{horario.hora_inicio:%H:%M:%S}",
                    "end": f"{clase.fecha.isoformat()}T{horario.hora_fin:%H:%M:%S}",
                    "allDay": False,
                    "className": f"materia-event docente-event estado-{clase.estado_planificacion}",
                    "backgroundColor": event_color,
                    "borderColor": event_color,
                    "textColor": readable_text_color(event_color),
                    "grupo": grupo.nombre,
                    "aula": str(aula),
                    "materia": materia.nombre,
                    "hora": f"{horario.hora_inicio:%H:%M} - {horario.hora_fin:%H:%M}",
                    "estado": clase.get_estado_planificacion_display(),
                    "url": str(reverse_lazy("academico:docente_clase_planificar", kwargs={"pk": clase.pk})),
                }
            )

        return render(
            request,
            self.template_name,
            {
                "title": "Mis planificaciones",
                "docente": docente,
                "calendar_events_json": json.dumps(calendar_events),
                "calendar_default_date": calendar_default_date,
                "has_events": bool(calendar_events),
                "planificacion_stats": stats,
                "status_tabs": status_tabs,
                "selected_filter": selected_filter,
                "selected_filter_label": self.get_filter_label(selected_filter),
                "tema_cards": tema_cards,
                "materia_cards": materia_cards,
                "grupos": grupos,
                "selected_grupo": selected_grupo,
                "planificacion_cards": planificacion_cards,
            },
        )

    def empty_stats(self):
        return {
            "total": 0,
            "pendiente": 0,
            "revision": 0,
            "rechazada": 0,
            "aprobada": 0,
            "por_atender": 0,
            "avance": 0,
        }

    def get_planificacion_stats(self, clases):
        stats = self.empty_stats()
        stats["total"] = len(clases)
        for clase in clases:
            if clase.estado_planificacion in stats:
                stats[clase.estado_planificacion] += 1
        stats["por_atender"] = stats["pendiente"] + stats["rechazada"]
        stats["avance"] = round((stats["aprobada"] / stats["total"]) * 100) if stats["total"] else 0
        return stats

    def get_selected_filter(self, requested_filter):
        valid_filters = {item["key"] for item in self.status_filters}
        if requested_filter in valid_filters:
            return requested_filter
        return "todas"

    def get_filter_label(self, selected_filter):
        filter_item = next((item for item in self.status_filters if item["key"] == selected_filter), None)
        return filter_item["label"] if filter_item else ""

    def get_status_tabs(self, selected_filter, stats):
        base_url = reverse_lazy("academico:docente_horarios")
        tabs = []
        for item in self.status_filters:
            count = stats["total"] if item["states"] is None else sum(stats[state] for state in item["states"])
            tabs.append(
                {
                    **item,
                    "count": count,
                    "url": f"{base_url}?{urlencode({'estado': item['key']})}",
                    "is_active": item["key"] == selected_filter,
                }
            )
        return tabs

    def filter_clases(self, clases, selected_filter):
        filter_item = next((item for item in self.status_filters if item["key"] == selected_filter), None)
        if not filter_item or filter_item["states"] is None:
            return clases
        allowed_states = set(filter_item["states"])
        return [clase for clase in clases if clase.estado_planificacion in allowed_states]

    def get_docente_planificaciones_tema_queryset(self, docente):
        return (
            PlanificacionTema.objects.select_related(
                "profesor_materia_curso__materia_curso__materia",
                "profesor_materia_curso__materia_curso__grupo",
                "tema",
                "tema__planificacion",
            )
            .prefetch_related("tema__subtemas_planificacion")
            .filter(profesor_materia_curso__partner=docente)
            .order_by(
                "profesor_materia_curso__materia_curso__grupo__nombre",
                "profesor_materia_curso__materia_curso__materia__nombre",
                "tema__orden",
                "tema__nombre",
            )
        )

    def topic_matches_filter(self, card, selected_filter):
        if selected_filter == "todas":
            return True
        if selected_filter == "trabajo":
            return card["work_count"] > 0
        return card["stats"].get(selected_filter, 0) > 0

    def filter_topic_classes(self, class_cards, selected_filter):
        if selected_filter == "todas":
            return class_cards
        states = {"pendiente", "rechazada"} if selected_filter == "trabajo" else {selected_filter}
        return [card for card in class_cards if card["estado"] in states]

    def build_tema_card(self, planificacion_tema, clases):
        tema = planificacion_tema.tema
        materia_curso = planificacion_tema.profesor_materia_curso.materia_curso
        subtemas = list(tema.subtemas_planificacion.all())
        topic_classes = [
            clase
            for clase in clases
            if clase.materia_curso_id == materia_curso.pk and self.class_has_topic(clase, tema)
        ]
        covered_subtema_ids = {
            subtema.pk
            for clase in topic_classes
            for subtema in self.class_topic_subtemas(clase, tema)
        }
        topic_subtema_ids = {subtema.pk for subtema in subtemas}
        covered_subtema_count = len(covered_subtema_ids & topic_subtema_ids)
        pending_subtema_count = max(len(subtemas) - covered_subtema_count, 0)
        available_classes = [
            clase
            for clase in clases
            if (
                clase.materia_curso_id == materia_curso.pk
                and not self.class_has_topic(clase, tema)
                and clase.estado_planificacion not in CLASS_ASSIGNMENT_LOCK_STATES
            )
        ]
        assignable_classes = available_classes
        stats = self.empty_topic_stats()
        stats["total"] = len(topic_classes)
        for clase in topic_classes:
            if clase.estado_planificacion in stats:
                stats[clase.estado_planificacion] += 1
        needs_more_classes = not topic_classes or bool(pending_subtema_count)
        work_count = stats["pendiente"] + stats["rechazada"]
        if needs_more_classes:
            work_count += len(assignable_classes)
        return {
            "tema": tema,
            "planificacion_tema": planificacion_tema,
            "materia": materia_curso.materia,
            "grupo": materia_curso.grupo,
            "detalle": tema.detalle,
            "subtemas": subtemas,
            "covered_subtema_count": covered_subtema_count,
            "pending_subtema_count": pending_subtema_count,
            "temario_progress": round((covered_subtema_count / len(subtemas)) * 100) if subtemas else 0,
            "available_count": len(assignable_classes),
            "assigned_count": len(topic_classes),
            "needs_more_classes": needs_more_classes,
            "work_count": work_count,
            "stats": stats,
            "classes": [
                self.build_topic_class_card(clase, tema, planificacion_tema.pk)
                for clase in topic_classes
            ],
            "url": reverse_lazy("academico:docente_tema_planificar", kwargs={"pk": planificacion_tema.pk}),
        }

    def empty_topic_stats(self):
        return {
            "total": 0,
            "pendiente": 0,
            "revision": 0,
            "rechazada": 0,
            "aprobada": 0,
        }

    def class_has_topic(self, clase, tema):
        return clase.tema_id == tema.pk or any(
            item.tema_id == tema.pk for item in clase.clase_temas.all()
        )

    def class_topic_subtemas(self, clase, tema):
        relations = sorted(
            clase.clase_subtemas.all(),
            key=lambda item: (item.orden, item.subtema.orden, item.subtema.nombre),
        )
        subtemas = [item.subtema for item in relations]
        if not subtemas and clase.subtema_id:
            subtemas = [clase.subtema]
        return [subtema for subtema in subtemas if subtema.tema_id == tema.pk]

    def build_topic_class_card(self, clase, tema, planificacion_tema_id):
        estado = clase.estado_planificacion
        action_labels = {
            "pendiente": "Planificar clase",
            "revision": "Ver envío",
            "rechazada": "Corregir clase",
            "aprobada": "Ver clase",
        }
        return {
            "clase": clase,
            "horario": clase.horario_aula_curso.horario_dia.horario,
            "aula": clase.horario_aula_curso.aula_curso.aula,
            "subtemas": self.class_topic_subtemas(clase, tema),
            "estado": estado,
            "estado_label": "Borrador" if estado == "pendiente" else clase.get_estado_planificacion_display(),
            "action_label": action_labels.get(estado, "Abrir clase"),
            "url": (
                f"{reverse_lazy('academico:docente_clase_planificar', kwargs={'pk': clase.pk})}"
                f"?{urlencode({'from_planificacion_tema': planificacion_tema_id})}"
            ),
        }

    def build_planificacion_card(self, clase):
        horario = clase.horario_aula_curso.horario_dia.horario
        competencias = list(clase.competencias.all())
        estrategias = clase.get_estrategias_planificadas()
        recursos = list(clase.recursos.all())
        subtemas = clase.get_subtemas_planificados()
        temas = clase.get_temas_planificados()
        selected_subtema_tema_ids = {subtema.tema_id for subtema in subtemas}
        observaciones = clase.observaciones_revision or {}
        steps = [
            {
                "label": "Tema",
                "done": bool(temas) and all(
                    tema.pk in selected_subtema_tema_ids or not tema.subtemas_planificacion.exists()
                    for tema in temas
                ),
                "note": observaciones.get("tema", ""),
            },
            {"label": "Competencias", "done": bool(competencias), "note": observaciones.get("competencias", "")},
            {"label": "Estrategias", "done": bool(estrategias), "note": observaciones.get("estrategias", "")},
            {"label": "Recursos", "done": bool(recursos), "note": observaciones.get("recursos", "")},
        ]
        completed_steps = sum(1 for item in steps if item["done"])
        action_labels = {
            "pendiente": "Planificar",
            "revision": "Ver envio",
            "rechazada": "Corregir",
            "aprobada": "Ver",
        }
        return {
            "clase": clase,
            "horario": horario,
            "estado": clase.estado_planificacion,
            "estado_label": clase.get_estado_planificacion_display(),
            "aula": clase.horario_aula_curso.aula_curso.aula,
            "grupo": clase.materia_curso.grupo,
            "materia": clase.materia_curso.materia,
            "tema": clase.tema,
            "temas": temas,
            "temas_label": clase.get_temas_label(),
            "subtema": clase.subtema,
            "subtemas": subtemas,
            "steps": steps,
            "completed_steps": completed_steps,
            "progress": round((completed_steps / len(steps)) * 100),
            "revision_note": clase.notas_revision if clase.estado_planificacion == "rechazada" else "",
            "is_late": clase.fecha < timezone.localdate() and clase.estado_planificacion in {"pendiente", "rechazada"},
            "action_label": action_labels.get(clase.estado_planificacion, "Abrir"),
            "url": reverse_lazy("academico:docente_clase_planificar", kwargs={"pk": clase.pk}),
            "can_take_attendance": clase.fecha == timezone.localdate() and not clase.asistencia_cerrada,
            "attendance_closed": clase.asistencia_cerrada,
            "attendance_url": reverse_lazy("academico:docente_clase_asistencia", kwargs={"pk": clase.pk}),
        }


class DocenteAsistenciasView(LoginRequiredMixin, View):
    template_name = "academico/docente_asistencias.html"
    valid_statuses = {"pendientes", "tomadas"}

    def get_docente(self):
        docente = getattr(self.request.user, "partner", None)
        if docente and docente.es_docente and docente.activo:
            return docente
        return None

    def get_clases_queryset(self, docente):
        return (
            Clase.objects.select_related(
                "materia_curso__materia",
                "materia_curso__grupo",
                "horario_aula_curso__aula_curso__aula",
                "horario_aula_curso__horario_dia__horario",
            )
            .filter(docente_responsable_filter(docente))
            .distinct()
        )

    def get(self, request):
        docente = self.get_docente()
        if not docente:
            return render(
                request,
                self.template_name,
                {
                    "title": "Asistencias",
                    "docente": None,
                    "selected_status": "pendientes",
                    "pending_count": 0,
                    "taken_count": 0,
                    "attendance_cards": [],
                },
            )

        today = timezone.localdate()
        clases = self.get_clases_queryset(docente)
        pendientes = clases.filter(fecha=today, asistencia_cerrada=False).order_by(
            "horario_aula_curso__horario_dia__horario__hora_inicio",
            "materia_curso__grupo__nombre",
        )
        tomadas = clases.filter(asistencia_cerrada=True).order_by(
            "-fecha",
            "-horario_aula_curso__horario_dia__horario__hora_inicio",
        )
        pending_count = pendientes.count()
        taken_count = tomadas.count()
        selected_status = request.GET.get("estado") or ("pendientes" if pending_count else "tomadas")
        if selected_status not in self.valid_statuses:
            selected_status = "pendientes"
        selected_clases = pendientes if selected_status == "pendientes" else tomadas

        roster_view = DocenteClaseAsistenciaView()
        attendance_cards = []
        for clase in selected_clases:
            rows, _ = roster_view.get_roster_rows(clase)
            registered_count = sum(1 for row in rows if row["attendance"])
            horario = clase.horario_aula_curso.horario_dia.horario
            attendance_cards.append(
                {
                    "clase": clase,
                    "materia": clase.materia_curso.materia,
                    "grupo": clase.materia_curso.grupo,
                    "aula": clase.horario_aula_curso.aula_curso.aula,
                    "horario": horario,
                    "student_count": len(rows),
                    "registered_count": registered_count,
                    "is_taken": clase.asistencia_cerrada,
                    "url": reverse_lazy("academico:docente_clase_asistencia", kwargs={"pk": clase.pk}),
                }
            )

        return render(
            request,
            self.template_name,
            {
                "title": "Asistencias",
                "docente": docente,
                "today": today,
                "selected_status": selected_status,
                "pending_count": pending_count,
                "taken_count": taken_count,
                "attendance_cards": attendance_cards,
            },
        )


class CalificacionesPermissionMixin(PermissionRequiredMixin):
    permission_required = "academico.access_docente_calificaciones"

    def has_permission(self):
        return self.request.user.has_perm("academico.access_all_calificaciones") or super().has_permission()


class DocenteCalificacionesMixin:
    def can_view_all_grades(self):
        return self.request.user.has_perm("academico.access_all_calificaciones")

    def get_docente(self):
        docente = getattr(self.request.user, "partner", None)
        if docente and docente.es_docente and docente.activo:
            return docente
        return None

    def get_materias_queryset(self, docente):
        if not docente and not self.can_view_all_grades():
            return MateriaCurso.objects.none()
        queryset = MateriaCurso.objects.select_related("materia", "grupo", "aula_moodle")
        if not self.can_view_all_grades():
            queryset = queryset.filter(
                profesor_materia_cursos__partner=docente,
                profesor_materia_cursos__auto_generada_por_clases=False,
            )
        return queryset.distinct().order_by("grupo__nombre", "materia__nombre")

    def get_materia_curso(self, docente, materia_curso_pk):
        return get_object_or_404(self.get_materias_queryset(docente), pk=materia_curso_pk)

    @staticmethod
    def get_moodle_course(materia_curso):
        try:
            return materia_curso.aula_moodle
        except MoodleCurso.DoesNotExist:
            return None

    @staticmethod
    def get_roster(materia_curso):
        return list(
            Partner.objects.filter(
                grupo_asignaciones__grupo=materia_curso.grupo,
                grupo_asignaciones__estado="activo",
                es_estudiante=True,
                activo=True,
            )
            .distinct()
            .order_by("apellido", "nombre", "pk")
        )


class DocenteCalificacionesView(LoginRequiredMixin, CalificacionesPermissionMixin, DocenteCalificacionesMixin, View):
    template_name = "academico/docente_calificaciones.html"

    def get(self, request):
        docente = self.get_docente()
        course_cards = []
        for materia_curso in self.get_materias_queryset(docente):
            moodle_course = self.get_moodle_course(materia_curso)
            roster_count = len(self.get_roster(materia_curso))
            confirmed_count = 0
            activity_count = 0
            last_sync = None
            if moodle_course:
                confirmed_count = moodle_course.matriculas.filter(
                    rol="Alumno", confirmada=True
                ).count()
                grades = MoodleCalificacion.objects.filter(
                    matricula__curso=moodle_course,
                    activa=True,
                )
                activity_count = grades.filter(tipo="mod").order_by().values("item_id").distinct().count()
                last_sync = grades.aggregate(last=Max("sincronizada_en"))["last"]
            course_cards.append(
                {
                    "materia_curso": materia_curso,
                    "moodle_course": moodle_course,
                    "student_count": roster_count,
                    "confirmed_count": confirmed_count,
                    "activity_count": activity_count,
                    "last_sync": last_sync,
                    "url": (
                        reverse_lazy(
                            "academico:docente_calificaciones_detalle",
                            kwargs={"materia_curso_pk": materia_curso.pk},
                        )
                        if moodle_course
                        else ""
                    ),
                }
            )
        return render(
            request,
            self.template_name,
            {
                "title": "Calificaciones",
                "docente": docente,
                "can_view_all_grades": self.can_view_all_grades(),
                "course_cards": course_cards,
            },
        )


class DocenteCalificacionesDetalleView(
    LoginRequiredMixin,
    CalificacionesPermissionMixin,
    DocenteCalificacionesMixin,
    View,
):
    template_name = "academico/docente_calificaciones_detalle.html"

    def post(self, request, materia_curso_pk):
        wants_json = (
            request.headers.get("X-Requested-With") == "XMLHttpRequest"
            or "application/json" in request.headers.get("Accept", "")
        )

        def json_response(ok, icon, title, message, status=200, result=None):
            return JsonResponse(
                {
                    "ok": ok,
                    "icon": icon,
                    "title": title,
                    "message": message,
                    "result": result or {},
                },
                status=status,
            )

        docente = self.get_docente()
        materia_curso = self.get_materia_curso(docente, materia_curso_pk)
        moodle_course = self.get_moodle_course(materia_curso)
        detail_url = "academico:docente_calificaciones_detalle"
        if not moodle_course or not moodle_course.curso_id:
            message = "Esta materia todavía no tiene un aula Moodle disponible."
            if wants_json:
                return json_response(False, "error", "Aula no disponible", message, status=400)
            messages.error(request, message)
            return redirect(detail_url, materia_curso_pk=materia_curso.pk)

        from .moodle import MoodleError
        from .moodle_grades import sync_course_grades

        try:
            result = sync_course_grades(moodle_course)
        except MoodleError as exc:
            message = f"No fue posible recuperar las notas. {exc}"
            if wants_json:
                return json_response(False, "error", "No se recuperaron las notas", message, status=502)
            messages.error(request, message)
        else:
            if result["students"]:
                message = (
                    f"Se actualizaron las notas de {result['students']} alumnos "
                    f"y {result['activities']} actividades."
                )
                if wants_json:
                    return json_response(
                        True,
                        "success",
                        "Calificaciones recuperadas",
                        message,
                        result=result,
                    )
                messages.success(request, message)
            else:
                message = "El aula no tiene alumnos confirmados en Moodle para recuperar sus notas."
                if wants_json:
                    return json_response(
                        False,
                        "warning",
                        "No hay alumnos vinculados",
                        message,
                    )
                messages.warning(
                    request,
                    message,
                )
        return redirect(detail_url, materia_curso_pk=materia_curso.pk)

    def get(self, request, materia_curso_pk):
        docente = self.get_docente()
        materia_curso = self.get_materia_curso(docente, materia_curso_pk)
        moodle_course = self.get_moodle_course(materia_curso)
        roster = self.get_roster(materia_curso)

        enrollments = {}
        activity_map = {}
        last_sync = None
        if moodle_course:
            grade_queryset = MoodleCalificacion.objects.filter(activa=True).order_by(
                "modulo_curso_id", "item_id"
            )
            moodle_enrollments = MoodleMatricula.objects.select_related(
                "cuenta__persona"
            ).prefetch_related(
                Prefetch("calificaciones", queryset=grade_queryset, to_attr="active_grades")
            ).filter(
                curso=moodle_course,
                rol="Alumno",
                confirmada=True,
            )
            for enrollment in moodle_enrollments:
                enrollments[enrollment.cuenta.persona_id] = enrollment
                for grade in enrollment.active_grades:
                    if grade.tipo == "mod":
                        activity_map.setdefault(grade.item_id, grade)
                    if last_sync is None or grade.sincronizada_en > last_sync:
                        last_sync = grade.sincronizada_en

        activities = sorted(
            activity_map.values(),
            key=lambda grade: (
                grade.modulo_curso_id is None,
                grade.modulo_curso_id or 0,
                grade.nombre.lower(),
                grade.item_id,
            ),
        )
        module_labels = {
            "assign": "Tarea",
            "quiz": "Cuestionario",
            "forum": "Foro",
            "lesson": "Lección",
            "workshop": "Taller",
            "h5pactivity": "H5P",
            "scorm": "SCORM",
        }
        for activity in activities:
            activity.module_label = module_labels.get(
                activity.modulo.lower(),
                activity.modulo or "Actividad",
            )
        rows = []
        graded_cell_count = 0
        for student in roster:
            enrollment = enrollments.get(student.pk)
            grade_by_item = {}
            course_total = None
            if enrollment:
                for grade in enrollment.active_grades:
                    if grade.tipo == "mod":
                        grade_by_item[grade.item_id] = grade
                    elif grade.tipo == "course":
                        course_total = grade
            cells = []
            for activity in activities:
                grade = grade_by_item.get(activity.item_id)
                if grade and (grade.nota is not None or grade.nota_formateada not in {"", "-"}):
                    graded_cell_count += 1
                cells.append({"grade": grade})
            rows.append(
                {
                    "student": student,
                    "enrollment": enrollment,
                    "cells": cells,
                    "course_total": course_total,
                }
            )

        return render(
            request,
            self.template_name,
            {
                "title": "Calificaciones",
                "docente": docente,
                "can_view_all_grades": self.can_view_all_grades(),
                "materia_curso": materia_curso,
                "moodle_course": moodle_course,
                "activities": activities,
                "rows": rows,
                "student_count": len(rows),
                "moodle_student_count": len(enrollments),
                "activity_count": len(activities),
                "graded_cell_count": graded_cell_count,
                "last_sync": last_sync,
            },
        )


class DocenteCalendarioMixin:
    weekday_headers = ["Lunes", "Martes", "Miercoles", "Jueves", "Viernes", "Sabado", "Domingo"]

    def get_docente(self):
        docente = getattr(self.request.user, "partner", None)
        if docente and docente.es_docente:
            return docente
        return None

    def get_selected_date(self):
        selected = (self.request.GET.get("fecha") or "").strip()
        if selected:
            try:
                return date.fromisoformat(selected)
            except ValueError:
                pass
        return timezone.localdate()

    def get_week_bounds(self, selected_date):
        week_start = selected_date - timedelta(days=selected_date.weekday())
        return week_start, week_start + timedelta(days=6)

    def get_docente_clases_queryset(self, docente):
        return (
            Clase.objects.select_related(
                "materia_curso__materia",
                "materia_curso__grupo",
                "docente",
                "tema",
                "subtema",
                "horario_aula_curso__aula_curso__aula",
                "horario_aula_curso__horario_dia__dia",
                "horario_aula_curso__horario_dia__horario",
            )
            .prefetch_related("clase_temas__tema", "clase_subtemas__subtema")
            .filter(docente_responsable_filter(docente))
            .distinct()
            .order_by(
                "fecha",
                "horario_aula_curso__horario_dia__horario__hora_inicio",
                "materia_curso__grupo__nombre",
                "materia_curso__materia__nombre",
            )
        )

    def build_schedule_row(self, clase):
        horario = clase.horario_aula_curso.horario_dia.horario
        materia = clase.materia_curso.materia
        grupo = clase.materia_curso.grupo
        aula = clase.horario_aula_curso.aula_curso.aula
        return {
            "clase": clase,
            "fecha": clase.fecha,
            "weekday": clase.fecha.weekday(),
            "time_key": (horario.hora_inicio, horario.hora_fin),
            "hora": f"{horario.hora_inicio:%H:%M} - {horario.hora_fin:%H:%M}",
            "materia": materia.nombre,
            "materia_corta": materia.nombre_corto or materia.nombre,
            "grupo": grupo.nombre,
            "aula": str(aula),
            "tema": clase.get_temas_label(),
            "subtema": clase.get_subtemas_label(),
            "estado": clase.get_estado_planificacion_display(),
            "color": materia.color,
            "url": str(reverse_lazy("academico:docente_clase_planificar", kwargs={"pk": clase.pk})),
        }

    def build_calendar_event(self, clase):
        row = self.build_schedule_row(clase)
        start_time, end_time = row["time_key"]
        event_color = row["color"]
        title = f"{row['materia_corta']} · {row['grupo']}"
        return {
            "id": clase.pk,
            "title": title,
            "start": f"{row['fecha'].isoformat()}T{start_time:%H:%M:%S}",
            "end": f"{row['fecha'].isoformat()}T{end_time:%H:%M:%S}",
            "allDay": False,
            "className": f"materia-event docente-schedule-event estado-{clase.estado_planificacion}",
            "backgroundColor": event_color,
            "borderColor": event_color,
            "textColor": readable_text_color(event_color),
            "materia": row["materia"],
            "grupo": row["grupo"],
            "aula": row["aula"],
            "hora": row["hora"],
            "tema": row["tema"],
            "subtema": row["subtema"],
            "estado": row["estado"],
            "url": row["url"],
        }


class DocenteCalendarioView(LoginRequiredMixin, DocenteCalendarioMixin, View):
    template_name = "academico/docente_calendario.html"

    def get(self, request):
        docente = self.get_docente()
        selected_date = self.get_selected_date()
        week_start, week_end = self.get_week_bounds(selected_date)
        export_base_url = reverse_lazy("academico:docente_calendario_exportar")
        export_url = f"{export_base_url}?{urlencode({'fecha': selected_date.isoformat()})}"
        context = {
            "title": "Mi calendario",
            "docente": docente,
            "selected_date": selected_date,
            "week_start": week_start,
            "week_end": week_end,
            "calendar_events_json": json.dumps([]),
            "calendar_default_date": selected_date.isoformat(),
            "has_events": False,
            "week_count": 0,
            "total_count": 0,
            "materia_count": 0,
            "grupo_count": 0,
            "export_base_url": export_base_url,
            "export_url": export_url,
        }
        if not docente:
            return render(request, self.template_name, context)

        clases = list(self.get_docente_clases_queryset(docente))
        week_rows = [self.build_schedule_row(clase) for clase in clases if week_start <= clase.fecha <= week_end]
        context.update(
            {
                "calendar_events_json": json.dumps([self.build_calendar_event(clase) for clase in clases]),
                "has_events": bool(clases),
                "week_count": len(week_rows),
                "total_count": len(clases),
                "materia_count": len({row["materia"] for row in week_rows}),
                "grupo_count": len({row["grupo"] for row in week_rows}),
            }
        )
        return render(request, self.template_name, context)


class DocenteCalendarioExportView(LoginRequiredMixin, DocenteCalendarioMixin, View):
    def get(self, request):
        docente = self.get_docente()
        if not docente:
            return HttpResponse("Tu usuario no esta vinculado a un docente activo.", status=403)

        selected_date = self.get_selected_date()
        week_start, week_end = self.get_week_bounds(selected_date)
        rows = [
            self.build_schedule_row(clase)
            for clase in self.get_docente_clases_queryset(docente).filter(fecha__range=(week_start, week_end))
        ]
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = safe_sheet_title("Mi horario")
        self.write_week_sheet(sheet, docente, week_start, week_end, rows)

        output = BytesIO()
        workbook.save(output)
        output.seek(0)
        filename = f"mi_horario_{week_start:%Y%m%d}.xlsx"
        response = HttpResponse(
            output.getvalue(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response

    def write_week_sheet(self, sheet, docente, week_start, week_end, rows):
        title_fill = PatternFill("solid", fgColor="DCEBFF")
        header_fill = PatternFill("solid", fgColor="0F766E")
        time_fill = PatternFill("solid", fgColor="134E4A")
        empty_fill = PatternFill("solid", fgColor="FFFFFF")
        thin = Side(style="thin", color="D7DEE8")
        border = Border(left=thin, right=thin, top=thin, bottom=thin)
        center = Alignment(horizontal="center", vertical="center", wrap_text=True)
        schedule_alignment = Alignment(horizontal="center", vertical="top", wrap_text=True)

        sheet.merge_cells(start_row=1, start_column=1, end_row=1, end_column=8)
        title_cell = sheet.cell(row=1, column=1, value=f"Horario semanal - {docente.nombre}")
        title_cell.font = Font(bold=True, size=14, color="111827")
        title_cell.fill = title_fill
        title_cell.alignment = center

        sheet.merge_cells(start_row=2, start_column=1, end_row=2, end_column=8)
        week_cell = sheet.cell(row=2, column=1, value=f"Semana {week_start:%d/%m/%Y} - {week_end:%d/%m/%Y}")
        week_cell.font = Font(bold=True, color="111827")
        week_cell.fill = title_fill
        week_cell.alignment = center

        sheet.cell(row=4, column=1, value="Hora")
        for col, day in enumerate(self.weekday_headers, start=2):
            day_date = week_start + timedelta(days=col - 2)
            sheet.cell(row=4, column=col, value=f"{day}\n{day_date:%d/%m}")
        for col in range(1, 9):
            cell = sheet.cell(row=4, column=col)
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = header_fill
            cell.border = border
            cell.alignment = center

        time_slots = sorted({row["time_key"] for row in rows})
        week_matrix = {}
        for row in rows:
            week_matrix.setdefault((row["time_key"], row["weekday"]), []).append(row)

        current_row = 5
        if not time_slots:
            sheet.merge_cells(start_row=current_row, start_column=1, end_row=current_row, end_column=8)
            cell = sheet.cell(row=current_row, column=1, value="Sin clases asignadas en esta semana.")
            cell.alignment = center
            cell.border = border
        for time_slot in time_slots:
            start_time, end_time = time_slot
            time_cell = sheet.cell(row=current_row, column=1, value=f"{start_time:%H:%M} - {end_time:%H:%M}")
            time_cell.font = Font(bold=True, color="FFFFFF")
            time_cell.fill = time_fill
            time_cell.border = border
            time_cell.alignment = center
            max_lines = 1
            for weekday in range(7):
                cell = sheet.cell(row=current_row, column=weekday + 2)
                entries = week_matrix.get((time_slot, weekday), [])
                if entries:
                    cell.value = "\n\n".join(self.schedule_label(row) for row in entries)
                    cell.fill = PatternFill("solid", fgColor=xlsx_color(entries[0]["color"]))
                    cell.font = Font(color=xlsx_color(readable_text_color(entries[0]["color"])), bold=True, size=9)
                    max_lines = max(max_lines, estimated_schedule_wrapped_lines(cell.value))
                else:
                    cell.value = ""
                    cell.fill = empty_fill
                cell.border = border
                cell.alignment = schedule_alignment
            sheet.row_dimensions[current_row].height = schedule_export_row_height(max_lines)
            current_row += 1

        widths = [18] + [SCHEDULE_EXPORT_COLUMN_WIDTH] * 7
        for col, width in enumerate(widths, start=1):
            sheet.column_dimensions[get_column_letter(col)].width = width
        sheet.freeze_panes = "B5"

    def schedule_label(self, row):
        parts = [row["materia"], row["grupo"], row["aula"]]
        if row["tema"]:
            parts.append(row["tema"])
        if row["subtema"]:
            parts.append(row["subtema"])
        return "\n".join(parts)


class DocenteTemaPlanificacionView(LoginRequiredMixin, View):
    template_name = "academico/docente_tema_planificacion.html"

    def get_docente(self):
        docente = getattr(self.request.user, "partner", None)
        if docente and docente.es_docente:
            return docente
        return None

    def get_planificacion_tema(self):
        docente = self.get_docente()
        if not docente:
            return get_object_or_404(PlanificacionTema.objects.none(), pk=self.kwargs["pk"])
        return get_object_or_404(
            PlanificacionTema.objects.select_related(
                "profesor_materia_curso__materia_curso__materia",
                "profesor_materia_curso__materia_curso__grupo",
                "tema",
                "tema__planificacion",
            ).prefetch_related("tema__subtemas_planificacion"),
            pk=self.kwargs["pk"],
            profesor_materia_curso__partner=docente,
        )

    def get(self, request, pk):
        docente = self.get_docente()
        planificacion_tema = self.get_planificacion_tema()
        return render(request, self.template_name, self.get_context(docente, planificacion_tema))

    def post(self, request, pk):
        docente = self.get_docente()
        planificacion_tema = self.get_planificacion_tema()
        action = request.POST.get("tema_action")
        if action == "assign":
            return self.assign_class(request, docente, planificacion_tema)
        if action == "unassign":
            return self.unassign_class(request, docente, planificacion_tema)
        if action in {"save_class", "send_class"}:
            return self.save_class_plan(request, docente, planificacion_tema, send=action == "send_class")
        messages.error(request, "Accion no valida.")
        return self.redirect_to_topic(planificacion_tema)

    def redirect_to_topic(self, planificacion_tema, clase=None):
        url = str(reverse_lazy("academico:docente_tema_planificar", kwargs={"pk": planificacion_tema.pk}))
        if clase:
            url = f"{url}#clase-{clase.pk}"
        return redirect(url)

    def assign_class(self, request, docente, planificacion_tema):
        tema = planificacion_tema.tema
        clase = self.get_topic_class(request.POST.get("clase_id"), docente, planificacion_tema)
        if not clase:
            messages.error(request, "La clase seleccionada no esta disponible para este tema.")
            return self.redirect_to_topic(planificacion_tema)
        if clase.estado_planificacion in CLASS_ASSIGNMENT_LOCK_STATES:
            messages.error(request, "La clase ya fue enviada o aprobada y no se puede reasignar.")
            return self.redirect_to_topic(planificacion_tema)
        selected_subtemas, invalid_subtemas = self.get_subtemas_from_request(request, tema)
        if invalid_subtemas:
            messages.error(request, "Uno o mas subtemas seleccionados no pertenecen al tema.")
            return self.redirect_to_topic(planificacion_tema)
        clase.sync_temas_planificados([*clase.get_temas_planificados(), tema])
        other_topic_subtemas = [
            item for item in clase.get_subtemas_planificados() if item.tema_id != tema.pk
        ]
        clase.sync_subtemas_planificados([*other_topic_subtemas, *selected_subtemas])
        messages.success(request, "Clase agregada al tema. Ahora completa su planificacion.")
        return self.redirect_to_topic(planificacion_tema, clase)

    def unassign_class(self, request, docente, planificacion_tema):
        tema = planificacion_tema.tema
        clase = self.get_topic_class(request.POST.get("clase_id"), docente, planificacion_tema)
        if not clase or not clase.has_tema_planificado(tema):
            messages.error(request, "La clase no pertenece a este tema.")
            return self.redirect_to_topic(planificacion_tema)
        if clase.estado_planificacion in CLASS_ASSIGNMENT_LOCK_STATES:
            messages.error(request, "La clase ya fue enviada o aprobada y no se puede liberar.")
            return self.redirect_to_topic(planificacion_tema, clase)
        clase.sync_temas_planificados([
            item for item in clase.get_temas_planificados() if item.pk != tema.pk
        ])
        clase.sync_subtemas_planificados([
            item for item in clase.get_subtemas_planificados() if item.tema_id != tema.pk
        ])
        messages.success(request, "La clase quedo disponible para otro tema.")
        return self.redirect_to_topic(planificacion_tema)

    def save_class_plan(self, request, docente, planificacion_tema, send=False):
        tema = planificacion_tema.tema
        clase = self.get_topic_class(request.POST.get("clase_id"), docente, planificacion_tema)
        if not clase or not clase.has_tema_planificado(tema):
            messages.error(request, "La clase no pertenece a este tema.")
            return self.redirect_to_topic(planificacion_tema)
        if clase.estado_planificacion == "aprobada":
            messages.error(request, "La planificacion aprobada no se puede editar desde el perfil docente.")
            return self.redirect_to_topic(planificacion_tema, clase)

        selected_subtemas, invalid_subtemas = self.get_subtemas_from_request(request, tema)
        if invalid_subtemas:
            messages.error(request, "Uno o mas subtemas seleccionados no pertenecen al tema.")
            return self.redirect_to_topic(planificacion_tema, clase)
        selected_subtemas, new_subtema_names = self.resolve_inline_subtemas(
            tema,
            selected_subtemas,
            self.get_inline_new_subtema_names(request),
        )
        ready_errors = self.get_inline_ready_errors(request, tema, selected_subtemas, new_subtema_names) if send else []
        if ready_errors:
            for error in ready_errors:
                messages.error(request, error)
            return self.redirect_to_topic(planificacion_tema, clase)

        with transaction.atomic():
            created_subtemas = self.create_inline_subtemas(tema, new_subtema_names)
            clase.sync_temas_planificados([*clase.get_temas_planificados(), tema])
            other_topic_subtemas = [
                item for item in clase.get_subtemas_planificados() if item.tema_id != tema.pk
            ]
            clase.sync_subtemas_planificados([
                *other_topic_subtemas, *selected_subtemas, *created_subtemas
            ])
            materia = clase.materia_curso.materia
            self.sync_inline_tags(clase.competencias, Competencia, "competencias", materia)
            self.sync_inline_tags(clase.estrategias, Estrategia, "estrategias", materia)
            self.sync_inline_tags(clase.recursos, Recurso, "recursos", materia)
            if send:
                clase.estado_planificacion = "revision"
                clase.notas_revision = ""
                clase.observaciones_revision = {}
                clase.revisado_por = None
                clase.fecha_revision = None
                clase.revision_tema_ok = False
                clase.revision_detalle_ok = False
                clase.revision_competencias_ok = False
                clase.revision_estrategias_ok = False
                clase.revision_recursos_ok = False
                clase.save(update_fields=[
                    "estado_planificacion",
                    "notas_revision",
                    "observaciones_revision",
                    "revisado_por",
                    "fecha_revision",
                    "revision_tema_ok",
                    "revision_detalle_ok",
                    "revision_competencias_ok",
                    "revision_estrategias_ok",
                    "revision_recursos_ok",
                ])
            elif clase.estado_planificacion == "revision":
                clase.estado_planificacion = "pendiente"
                clase.save(update_fields=["estado_planificacion"])

        if send:
            messages.success(request, "Planificacion de la clase enviada a revision.")
        else:
            messages.success(request, "Planificacion de la clase guardada.")
        return self.redirect_to_topic(planificacion_tema, clase)

    def get_inline_ready_errors(self, request, tema, selected_subtemas, new_subtema_names=None):
        new_subtema_names = new_subtema_names or []
        errors = []
        if tema.subtemas_planificacion.exists() and not selected_subtemas and not new_subtema_names:
            errors.append("Selecciona al menos un subtema de la clase.")
        if not self.has_inline_tag_items(request, "competencias"):
            errors.append("Selecciona o agrega al menos una competencia.")
        if not self.has_inline_tag_items(request, "estrategias"):
            errors.append("Selecciona o agrega al menos una estrategia.")
        if not self.has_inline_tag_items(request, "recursos"):
            errors.append("Selecciona o agrega al menos un recurso.")
        return errors

    def has_inline_tag_items(self, request, prefix):
        return bool(self.get_inline_selected_ids(request, prefix) or self.get_inline_new_names(request, prefix))

    def get_inline_selected_ids(self, request, prefix):
        selected_ids = []
        for value in request.POST.getlist(f"{prefix}_existentes"):
            if str(value).isdigit() and int(value) not in selected_ids:
                selected_ids.append(int(value))
        return selected_ids

    def get_inline_new_names(self, request, prefix):
        raw_value = request.POST.get(f"{prefix}_nuevos") or ""
        names = []
        for value in raw_value.replace("\n", ",").split(","):
            name = value.strip()
            if name and name not in names:
                names.append(name)
        return names

    def get_inline_new_subtema_names(self, request):
        raw_value = request.POST.get("subtemas_nuevos") or ""
        names = []
        for value in raw_value.replace("\n", ",").split(","):
            name = value.strip()
            if name and name.lower() not in [item.lower() for item in names]:
                names.append(name)
        return names

    def resolve_inline_subtemas(self, tema, selected_subtemas, new_subtema_names):
        resolved = []
        resolved_ids = set()
        pending_names = []
        for subtema in selected_subtemas:
            if subtema.pk not in resolved_ids:
                resolved.append(subtema)
                resolved_ids.add(subtema.pk)
        for name in new_subtema_names:
            existing = Subtema.objects.filter(tema=tema, nombre__iexact=name).first()
            if existing:
                if existing.pk not in resolved_ids:
                    resolved.append(existing)
                    resolved_ids.add(existing.pk)
                continue
            if name.lower() not in [item.lower() for item in pending_names]:
                pending_names.append(name)
        return resolved, pending_names

    def create_inline_subtemas(self, tema, names):
        if not names:
            return []
        next_order = (Subtema.objects.filter(tema=tema).aggregate(max_order=Max("orden"))["max_order"] or 0) + 1
        created = []
        for offset, name in enumerate(names):
            created.append(Subtema.objects.create(tema=tema, nombre=name, orden=next_order + offset))
        return created

    def sync_inline_tags(self, relation, model, prefix, materia):
        posted_ids = self.get_inline_selected_ids(self.request, prefix)
        selected_by_id = {
            item.pk: item
            for item in planning_catalog_queryset(model, materia).filter(pk__in=posted_ids)
        }
        selected_items = [selected_by_id[item_id] for item_id in posted_ids if item_id in selected_by_id]
        selected_ids = [item.pk for item in selected_items]
        for item in selected_items:
            item.materias.add(materia)
        for name in self.get_inline_new_names(self.request, prefix):
            obj = get_or_create_planning_catalog_item(model, materia, name)
            if obj.pk not in selected_ids:
                selected_ids.append(obj.pk)
        relation.set(selected_ids)
        if prefix == "estrategias":
            relation.instance.sync_estrategias_orden(selected_ids)

    def get_topic_class(self, clase_id, docente, planificacion_tema):
        if not str(clase_id or "").isdigit():
            return None
        return self.get_clases_queryset(docente, planificacion_tema).filter(pk=clase_id).first()

    def get_subtemas_from_request(self, request, tema):
        subtema_ids = request.POST.getlist("subtema_ids")
        legacy_subtema_id = request.POST.get("subtema_id")
        if not subtema_ids and legacy_subtema_id:
            subtema_ids = [legacy_subtema_id]
        parsed_ids = []
        for value in subtema_ids:
            if not str(value or "").isdigit():
                return [], True
            subtema_id = int(value)
            if subtema_id not in parsed_ids:
                parsed_ids.append(subtema_id)
        if not parsed_ids:
            return [], False
        subtemas = Subtema.objects.filter(pk__in=parsed_ids, tema=tema)
        subtemas_by_id = {subtema.pk: subtema for subtema in subtemas}
        if len(subtemas_by_id) != len(parsed_ids):
            return [], True
        return [subtemas_by_id[subtema_id] for subtema_id in parsed_ids], False

    def get_clases_queryset(self, docente, planificacion_tema):
        materia_curso = planificacion_tema.profesor_materia_curso.materia_curso
        return (
            Clase.objects.select_related(
                "materia_curso__materia",
                "materia_curso__grupo",
                "docente",
                "tema",
                "subtema",
                "horario_aula_curso__aula_curso__aula",
                "horario_aula_curso__horario_dia__horario",
            )
            .prefetch_related(
                "competencias", "estrategias", "recursos",
                "clase_temas__tema", "clase_subtemas__subtema",
            )
            .filter(materia_curso=materia_curso)
            .filter(docente_responsable_filter(docente))
            .distinct()
            .order_by("fecha", "horario_aula_curso__horario_dia__horario__hora_inicio")
        )

    def get_context(self, docente, planificacion_tema):
        tema = planificacion_tema.tema
        materia_curso = planificacion_tema.profesor_materia_curso.materia_curso
        periodo = self.get_planificacion_periodo(materia_curso)
        clases = list(self.get_clases_queryset(docente, planificacion_tema)) if docente else []
        assigned_classes = [clase for clase in clases if clase.has_tema_planificado(tema)]
        available_classes = [
            clase
            for clase in clases
            if not clase.has_tema_planificado(tema)
            and clase.estado_planificacion not in CLASS_ASSIGNMENT_LOCK_STATES
        ]
        occupied_classes = [
            clase
            for clase in clases
            if not clase.has_tema_planificado(tema) and clase.get_temas_planificados()
        ]
        status_counts = {
            "pendiente": 0,
            "revision": 0,
            "rechazada": 0,
            "aprobada": 0,
        }
        for clase in assigned_classes:
            if clase.estado_planificacion in status_counts:
                status_counts[clase.estado_planificacion] += 1
        subtemas = list(tema.subtemas_planificacion.all().order_by("orden", "nombre"))
        subtema_ids = {subtema.pk for subtema in subtemas}
        covered_subtema_ids = clase_subtema_ids(assigned_classes, tema) & subtema_ids
        available_subtemas = [subtema for subtema in subtemas if subtema.pk not in covered_subtema_ids]
        pending_subtema_count = max(len(subtemas) - len(covered_subtema_ids), 0)
        assignment_blocker = self.get_assignment_blocker(tema, assigned_classes, covered_subtema_ids)
        assignable_classes = available_classes if not assignment_blocker else []
        tag_catalogs = self.get_inline_tag_catalogs(materia_curso.materia)
        return {
            "title": "Planificar tema",
            "docente": docente,
            "planificacion_tema": planificacion_tema,
            "tema": tema,
            "materia_curso": materia_curso,
            "periodo": periodo,
            "subtemas": subtemas,
            "available_subtemas": available_subtemas,
            "covered_subtema_count": len(covered_subtema_ids),
            "pending_subtema_count": pending_subtema_count,
            "temario_progress": round((len(covered_subtema_ids) / len(subtemas)) * 100) if subtemas else 0,
            "available_classes": [self.build_class_slot(clase, tema, subtemas, covered_subtema_ids, tag_catalogs) for clase in assignable_classes],
            "assigned_classes": [self.build_class_slot(clase, tema, subtemas, covered_subtema_ids, tag_catalogs) for clase in assigned_classes],
            "occupied_classes": [self.build_class_slot(clase, tema, subtemas, covered_subtema_ids, tag_catalogs) for clase in occupied_classes],
            "status_counts": status_counts,
            "assigned_count": len(assigned_classes),
            "available_count": len(assignable_classes),
            "raw_available_count": len(available_classes),
            "occupied_count": len(occupied_classes),
            "assignment_blocker": assignment_blocker,
            "can_add_class": not assignment_blocker and bool(assignable_classes),
            "approved_progress": round((status_counts["aprobada"] / len(assigned_classes)) * 100) if assigned_classes else 0,
            "list_url": reverse_lazy("academico:docente_horarios"),
        }

    def get_assignment_blocker(self, tema, assigned_classes, covered_subtema_ids):
        return ""

    def get_inline_tag_catalogs(self, materia):
        return {
            "competencias": list(planning_catalog_queryset(Competencia, materia)),
            "estrategias": list(planning_catalog_queryset(Estrategia, materia)),
            "recursos": list(planning_catalog_queryset(Recurso, materia)),
        }

    def get_planificacion_periodo(self, materia_curso):
        periodos = CursoPeriodo.objects.select_related("periodo").filter(curso=materia_curso.grupo)
        today = timezone.localdate()
        active = periodos.filter(periodo__fecha_inicio__lte=today, periodo__fecha_fin__gte=today).order_by(
            "-periodo__fecha_inicio"
        ).first()
        if active:
            return active.periodo
        latest = periodos.order_by("-periodo__fecha_inicio").first()
        return latest.periodo if latest else None

    def build_class_slot(self, clase, tema, subtemas=None, covered_subtema_ids=None, tag_catalogs=None):
        subtemas = subtemas or []
        covered_subtema_ids = covered_subtema_ids or set()
        tag_catalogs = tag_catalogs or self.get_inline_tag_catalogs(clase.materia_curso.materia)
        horario = clase.horario_aula_curso.horario_dia.horario
        competencias = list(clase.competencias.all())
        estrategias = clase.get_estrategias_planificadas()
        recursos = list(clase.recursos.all())
        selected_subtemas = [
            subtema for subtema in clase.get_subtemas_planificados()
            if subtema.tema_id == tema.pk
        ]
        selected_subtema_ids = {subtema.pk for subtema in selected_subtemas}
        visible_subtemas = list(subtemas)
        observaciones = clase.observaciones_revision or {}
        steps = [
            {"label": "Tema", "done": bool(clase.has_tema_planificado(tema) and (selected_subtemas or not subtemas)), "note": observaciones.get("tema", "")},
            {"label": "Competencias", "done": bool(competencias), "note": observaciones.get("competencias", "")},
            {"label": "Estrategias", "done": bool(estrategias), "note": observaciones.get("estrategias", "")},
            {"label": "Recursos", "done": bool(recursos), "note": observaciones.get("recursos", "")},
        ]
        completed_steps = sum(1 for step in steps if step["done"])
        url = str(reverse_lazy("academico:docente_clase_planificar", kwargs={"pk": clase.pk}))
        if clase.has_tema_planificado(tema):
            url = f"{url}?{urlencode({'from_planificacion_tema': self.kwargs['pk']})}"
        return {
            "clase": clase,
            "horario": horario,
            "aula": clase.horario_aula_curso.aula_curso.aula,
            "estado": clase.estado_planificacion,
            "estado_label": clase.get_estado_planificacion_display(),
            "tema": clase.tema,
            "temas_label": clase.get_temas_label(),
            "subtema": clase.subtema,
            "subtemas": selected_subtemas,
            "subtemas_label": clase.get_subtemas_label(),
            "subtema_options": [
                {
                    "subtema": subtema,
                    "selected": subtema.pk in selected_subtema_ids,
                    "available": True,
                }
                for subtema in visible_subtemas
            ],
            "tag_groups": self.build_inline_tag_groups(clase, tag_catalogs),
            "steps": steps,
            "progress": round((completed_steps / len(steps)) * 100),
            "url": url,
            "action_label": self.get_class_action_label(clase),
            "is_late": clase.fecha < timezone.localdate() and clase.estado_planificacion in {"pendiente", "rechazada"},
            "is_locked": clase.estado_planificacion in CLASS_ASSIGNMENT_LOCK_STATES,
            "can_edit": clase.estado_planificacion != "aprobada",
            "can_unassign": clase.has_tema_planificado(tema) and clase.estado_planificacion not in CLASS_ASSIGNMENT_LOCK_STATES,
            "revision_note": clase.notas_revision if clase.estado_planificacion == "rechazada" else "",
        }

    def build_inline_tag_groups(self, clase, tag_catalogs):
        estrategia_ids = [item.pk for item in clase.get_estrategias_planificadas()]
        specs = (
            ("Competencias", "competencias", "ri-medal-line", set(clase.competencias.values_list("id", flat=True)), "Nueva competencia"),
            ("Estrategias", "estrategias", "ri-route-line", estrategia_ids, "Nueva estrategia"),
            ("Recursos", "recursos", "ri-attachment-2", set(clase.recursos.values_list("id", flat=True)), "Nuevo recurso"),
        )
        groups = []
        for title, prefix, icon, selected_ids, placeholder in specs:
            catalog_items = list(tag_catalogs[prefix])
            if prefix == "estrategias":
                strategy_order = {item_id: index for index, item_id in enumerate(selected_ids)}
                catalog_items.sort(
                    key=lambda item: (
                        0 if item.pk in strategy_order else 1,
                        strategy_order.get(item.pk, 0),
                    )
                )
            options = [
                {
                    "obj": item,
                    "selected": item.pk in selected_ids,
                }
                for item in catalog_items
            ]
            groups.append(
                {
                    "title": title,
                    "prefix": prefix,
                    "icon": icon,
                    "placeholder": placeholder,
                    "selected_count": len(selected_ids),
                    "options": options,
                    "selected_options": [item for item in options if item["selected"]],
                }
            )
        return groups

    def get_class_action_label(self, clase):
        return {
            "pendiente": "Editar clase",
            "revision": "Ver clase",
            "rechazada": "Corregir clase",
            "aprobada": "Ver clase",
        }.get(clase.estado_planificacion, "Abrir")


class DireccionHorasDocenteView(DireccionRequiredMixin, View):
    permission_required = "academico.access_clasehoradocente"
    template_name = "academico/direccion_horas_docente.html"

    def get(self, request):
        return render(request, self.template_name, self.get_context())

    def post(self, request):
        if not request.user.has_perm("academico.change_clasehoradocente"):
            return self.handle_no_permission()
        clase = get_object_or_404(self.get_clases_queryset(), pk=request.POST.get("clase"))
        registro = self.get_hora_docente(clase)
        original_docente = self.get_docente_programado(clase)
        form = ClaseHoraDocenteForm(
            request.POST,
            instance=registro,
            clase=clase,
            docente_programado=original_docente,
            prefix=self.form_prefix(clase),
        )
        if form.is_valid():
            self.save_hora_docente(form, clase, request.user)
            messages.success(request, "Horas del docente guardadas correctamente.")
        else:
            messages.error(request, "Revisa los datos de horas del docente.")
            return render(request, self.template_name, self.get_context(active_form=form, active_clase=clase))
        return redirect(self.redirect_url())

    def get_context(self, active_form=None, active_clase=None):
        selected_fecha, fecha_value = self.get_date_value("fecha", timezone.localdate())
        selected_grupo = self.get_selected_grupo()
        selected_docente = self.get_selected_docente()
        clases = self.get_clases_queryset().filter(fecha=selected_fecha)
        if selected_grupo:
            clases = clases.filter(materia_curso__grupo=selected_grupo)
        if selected_docente:
            clases = clases.filter(
                docente_responsable_filter(selected_docente) | Q(hora_docente__docente=selected_docente)
            )
        rows = [self.build_row(clase, active_form, active_clase) for clase in clases.distinct()]
        return {
            "title": "Horas docente",
            "fecha_value": fecha_value,
            "selected_fecha": selected_fecha,
            "selected_grupo": selected_grupo,
            "selected_grupo_id": str(selected_grupo.pk) if selected_grupo else "",
            "selected_docente": selected_docente,
            "selected_docente_id": str(selected_docente.pk) if selected_docente else "",
            "grupos": Curso.objects.filter(activo=True).order_by("nombre"),
            "docentes": Partner.objects.filter(es_docente=True, activo=True).order_by("nombre", "apellido"),
            "rows": rows,
            "stats": self.get_stats(rows),
            "report_url": reverse_lazy("academico:direccion_horas_docente_reporte"),
            "can_change_teacher_hours": self.request.user.has_perm("academico.change_clasehoradocente"),
            "can_view_teacher_hours_report": self.request.user.has_perm("academico.report_clasehoradocente"),
        }

    def get_clases_queryset(self):
        return (
            Clase.objects.select_related(
                "materia_curso__materia",
                "materia_curso__grupo",
                "docente",
                "hora_docente__docente",
                "hora_docente__docente_reemplazado",
                "horario_aula_curso__aula_curso__aula",
                "horario_aula_curso__horario_dia__horario",
            )
            .prefetch_related("materia_curso__profesor_materia_cursos__partner")
            .order_by(
                "fecha",
                "horario_aula_curso__horario_dia__horario__hora_inicio",
                "materia_curso__grupo__nombre",
                "materia_curso__materia__nombre",
            )
        )

    def build_row(self, clase, active_form=None, active_clase=None):
        registro = self.get_hora_docente(clase)
        original_docentes = get_clase_docentes(clase)
        original_docente = self.get_docente_programado(clase, original_docentes)
        form = active_form if active_clase and active_clase.pk == clase.pk else self.get_form(clase, registro, original_docente)
        horario = clase.horario_aula_curso.horario_dia.horario
        estado_value = form["estado"].value()
        return {
            "clase": clase,
            "registro": registro,
            "form": form,
            "form_prefix": self.form_prefix(clase),
            "docente_editable": estado_value == "reemplazo",
            "horario": horario,
            "horas_programadas": self.horas_programadas(clase),
            "horas_programadas_label": format_duration(self.horas_programadas(clase)),
            "docentes_programados": original_docentes,
            "estado_key": registro.estado if registro else "pendiente",
            "estado_label": registro.get_estado_display() if registro else "Pendiente",
            "docente_pagable": registro.docente if registro else None,
        }

    def get_form(self, clase, registro, original_docente):
        initial = {}
        if not registro:
            initial = {
                "estado": "pendiente",
                "docente": original_docente,
            }
        return ClaseHoraDocenteForm(
            instance=registro,
            clase=clase,
            docente_programado=original_docente,
            prefix=self.form_prefix(clase),
            initial=initial,
        )

    def save_hora_docente(self, form, clase, user):
        registro = form.save(commit=False)
        original_docentes = get_clase_docentes(clase)
        original_docente = self.get_docente_programado(clase, original_docentes)
        registro.clase = clase
        if registro.estado == "asistio":
            registro.docente = original_docente
            registro.docente_reemplazado = None
        elif registro.estado == "reemplazo":
            registro.docente_reemplazado = original_docente if original_docente and original_docente != registro.docente else None
        else:
            registro.docente = None
            registro.docente_reemplazado = None
        registro.registrado_por = user
        registro.fecha_registro = timezone.now()
        registro.usuario_updated = user
        registro.full_clean()
        registro.save()
        return registro

    @staticmethod
    def get_hora_docente(clase):
        try:
            return clase.hora_docente
        except ClaseHoraDocente.DoesNotExist:
            return None

    @staticmethod
    def get_docente_programado(clase, docentes=None):
        docentes = docentes if docentes is not None else get_clase_docentes(clase)
        return docentes[0] if docentes else None

    @staticmethod
    def form_prefix(clase):
        return f"hora_{clase.pk}"

    @staticmethod
    def horas_programadas(clase):
        horario = clase.horario_aula_curso.horario_dia.horario
        inicio = horario.hora_inicio.hour * 60 + horario.hora_inicio.minute
        fin = horario.hora_fin.hour * 60 + horario.hora_fin.minute
        return minutes_to_duration(fin - inicio)

    def get_stats(self, rows):
        total_minutes = 0
        stats = {
            "clases": len(rows),
            "registradas": 0,
            "pendientes": 0,
            "reemplazos": 0,
            "horas": Decimal("0.00"),
            "horas_label": "0:00",
        }
        for row in rows:
            registro = row["registro"]
            if not registro or registro.estado == "pendiente":
                stats["pendientes"] += 1
                continue
            stats["registradas"] += 1
            if registro.estado == "reemplazo":
                stats["reemplazos"] += 1
            if registro.estado in {"asistio", "reemplazo"}:
                total_minutes += duration_to_minutes(registro.horas)
        stats["horas"] = minutes_to_duration(total_minutes)
        stats["horas_label"] = format_duration(stats["horas"])
        return stats

    def get_date_value(self, key, default):
        value = self.request.GET.get(key) or self.request.POST.get(key) or default.isoformat()
        try:
            parsed = date.fromisoformat(str(value))
        except ValueError:
            parsed = default
            value = default.isoformat()
        return parsed, value

    def get_selected_grupo(self):
        grupo_id = self.request.GET.get("grupo") or self.request.POST.get("grupo") or ""
        if not grupo_id:
            return None
        try:
            return Curso.objects.filter(pk=grupo_id, activo=True).first()
        except (TypeError, ValueError):
            return None

    def get_selected_docente(self):
        docente_id = self.request.GET.get("docente") or self.request.POST.get("docente") or ""
        if not docente_id:
            return None
        try:
            return Partner.objects.filter(pk=docente_id, es_docente=True, activo=True).first()
        except (TypeError, ValueError):
            return None

    def redirect_url(self):
        params = {"fecha": self.request.POST.get("fecha") or timezone.localdate().isoformat()}
        grupo = self.request.POST.get("grupo") or ""
        docente = self.request.POST.get("docente") or ""
        if grupo:
            params["grupo"] = grupo
        if docente:
            params["docente"] = docente
        return f"{reverse_lazy('academico:direccion_horas_docente')}?{urlencode(params)}"


class DireccionReporteHorasDocenteView(DireccionRequiredMixin, View):
    permission_required = (
        "academico.access_clasehoradocente",
        "academico.report_clasehoradocente",
    )
    template_name = "academico/direccion_reporte_horas_docente.html"

    def get(self, request):
        context = self.get_context()
        export = request.GET.get("export")
        if export == "excel":
            return self.export_excel(context)
        if export == "pdf":
            from .teacher_report_exports import export_teacher_hours_pdf

            institution = Empresa.objects.filter(activa=True).order_by("pk").first() or Empresa.objects.order_by("pk").first()
            return export_teacher_hours_pdf(context, institution)
        return render(request, self.template_name, context)

    def get_context(self):
        today = timezone.localdate()
        desde, desde_value = self.get_date_value("desde", today.replace(day=1))
        hasta, hasta_value = self.get_date_value("hasta", today)
        if desde > hasta:
            desde, hasta = hasta, desde
            desde_value, hasta_value = desde.isoformat(), hasta.isoformat()
        selected_docente = self.get_selected_docente()
        rows = self.get_rows(desde, hasta, selected_docente)
        return {
            "title": "Reporte horas docente",
            "desde": desde,
            "hasta": hasta,
            "desde_value": desde_value,
            "hasta_value": hasta_value,
            "selected_docente": selected_docente,
            "selected_docente_id": str(selected_docente.pk) if selected_docente else "",
            "docentes": Partner.objects.filter(es_docente=True, activo=True).order_by("nombre", "apellido"),
            "rows": rows,
            "stats": self.get_stats(rows),
            "excel_url": self.export_url(desde_value, hasta_value, selected_docente, "excel"),
            "pdf_url": self.export_url(desde_value, hasta_value, selected_docente, "pdf"),
            "daily_url": reverse_lazy("academico:direccion_horas_docente"),
        }

    def get_rows(self, desde, hasta, selected_docente):
        queryset = (
            ClaseHoraDocente.objects.select_related(
                "clase__materia_curso__materia",
                "clase__materia_curso__grupo",
                "clase__horario_aula_curso__aula_curso__aula",
                "clase__horario_aula_curso__horario_dia__horario",
                "docente",
                "docente_reemplazado",
                "registrado_por",
            )
            .filter(
                clase__fecha__gte=desde,
                clase__fecha__lte=hasta,
                estado__in=["asistio", "reemplazo"],
                horas__gt=0,
            )
            .order_by("clase__fecha", "docente__nombre", "clase__horario_aula_curso__horario_dia__horario__hora_inicio")
        )
        if selected_docente:
            queryset = queryset.filter(docente=selected_docente)
        return [self.build_row(registro) for registro in queryset]

    def build_row(self, registro):
        clase = registro.clase
        horario = clase.horario_aula_curso.horario_dia.horario
        return {
            "registro": registro,
            "clase": clase,
            "fecha": clase.fecha,
            "hora": f"{horario.hora_inicio:%H:%M} - {horario.hora_fin:%H:%M}",
            "grupo": clase.materia_curso.grupo,
            "aula": clase.horario_aula_curso.aula_curso.aula,
            "materia": clase.materia_curso.materia,
            "docente": registro.docente,
            "docente_reemplazado": registro.docente_reemplazado,
            "estado": registro.get_estado_display(),
            "horas": registro.horas,
            "horas_label": format_duration(registro.horas),
            "observacion": registro.observacion or "",
        }

    def get_stats(self, rows):
        docentes = {}
        total_minutes = 0
        reemplazos = 0
        for row in rows:
            total_minutes += duration_to_minutes(row["horas"])
            if row["registro"].estado == "reemplazo":
                reemplazos += 1
            if row["docente"]:
                docentes.setdefault(row["docente"].pk, Decimal("0.00"))
                docentes[row["docente"].pk] += row["horas"]
        return {
            "registros": len(rows),
            "horas": minutes_to_duration(total_minutes),
            "horas_label": format_duration(minutes_to_duration(total_minutes)),
            "docentes": len(docentes),
            "reemplazos": reemplazos,
        }

    def export_excel(self, context):
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = safe_sheet_title("Horas docente")
        headers = ["Fecha", "Horario", "Grupo", "Aula", "Materia", "Docente", "Estado", "Horas (H.MM)", "Reemplaza a", "Observacion"]
        for col, header in enumerate(headers, start=1):
            cell = sheet.cell(row=1, column=col, value=header)
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="2563EB")
            cell.alignment = Alignment(horizontal="center")

        current_row = 2
        for row in context["rows"]:
            values = [
                row["fecha"].strftime("%d/%m/%Y"),
                row["hora"],
                row["grupo"].nombre,
                str(row["aula"]),
                row["materia"].nombre,
                row["docente"].nombre_completo() if row["docente"] else "",
                row["estado"],
                float(row["horas"]),
                row["docente_reemplazado"].nombre_completo() if row["docente_reemplazado"] else "",
                row["observacion"],
            ]
            for col, value in enumerate(values, start=1):
                sheet.cell(row=current_row, column=col, value=value)
            sheet.cell(row=current_row, column=8).number_format = "0.00"
            current_row += 1

        sheet.cell(row=current_row + 1, column=7, value="Total horas").font = Font(bold=True)
        total_cell = sheet.cell(row=current_row + 1, column=8, value=float(context["stats"]["horas"]))
        total_cell.font = Font(bold=True)
        total_cell.number_format = "0.00"
        widths = [14, 18, 24, 18, 24, 28, 14, 10, 28, 36]
        for col, width in enumerate(widths, start=1):
            sheet.column_dimensions[get_column_letter(col)].width = width
        output = BytesIO()
        workbook.save(output)
        output.seek(0)
        response = HttpResponse(
            output.getvalue(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        response["Content-Disposition"] = 'attachment; filename="reporte_horas_docente.xlsx"'
        return response

    def export_url(self, desde_value, hasta_value, selected_docente, export):
        params = {"desde": desde_value, "hasta": hasta_value, "export": export}
        if selected_docente:
            params["docente"] = selected_docente.pk
        return f"{reverse_lazy('academico:direccion_horas_docente_reporte')}?{urlencode(params)}"

    def get_date_value(self, key, default):
        value = self.request.GET.get(key) or default.isoformat()
        try:
            parsed = date.fromisoformat(str(value))
        except ValueError:
            parsed = default
            value = default.isoformat()
        return parsed, value

    def get_selected_docente(self):
        docente_id = self.request.GET.get("docente") or ""
        if not docente_id:
            return None
        try:
            return Partner.objects.filter(pk=docente_id, es_docente=True, activo=True).first()
        except (TypeError, ValueError):
            return None


class DocenteClaseAsistenciaView(LoginRequiredMixin, View):
    template_name = "academico/docente_clase_asistencia.html"
    closed_attendance_permission = "academico.edit_closed_claseasistencia"

    def get_docente(self):
        docente = getattr(self.request.user, "partner", None)
        if docente and docente.es_docente:
            return docente
        return None

    def get_clase(self):
        docente = self.get_docente()
        clases = Clase.objects.select_related(
            "materia_curso__materia",
            "materia_curso__grupo",
            "docente",
            "horario_aula_curso__aula_curso__aula",
            "horario_aula_curso__horario_dia__horario",
        )
        if self.request.user.has_perm(self.closed_attendance_permission):
            if docente:
                clases = clases.filter(
                    Q(asistencia_cerrada=True) | docente_responsable_filter(docente)
                )
            else:
                clases = clases.filter(asistencia_cerrada=True)
        elif docente:
            clases = clases.filter(docente_responsable_filter(docente))
        else:
            clases = clases.none()
        return get_object_or_404(clases.distinct(), pk=self.kwargs["pk"])

    def can_edit_attendance(self, clase):
        if clase.asistencia_cerrada:
            return self.request.user.has_perm(self.closed_attendance_permission)
        return clase.fecha == timezone.localdate() and bool(self.get_docente())

    def get(self, request, pk):
        clase = self.get_clase()
        return render(request, self.template_name, self.get_context(clase))

    def post(self, request, pk):
        clase = self.get_clase()
        action = request.POST.get("attendance_action") or "save"
        if action == "close":
            date_response = self.ensure_attendance_date(request, clase)
            if date_response:
                return date_response
            return self.handle_close(request, clase)
        if action != "save":
            messages.error(request, "Accion no valida.")
            return redirect("academico:docente_clase_asistencia", pk=clase.pk)
        if not self.can_edit_attendance(clase):
            messages.error(request, "No tienes permiso para modificar esta asistencia.")
            return redirect("academico:docente_clase_asistencia", pk=clase.pk)
        rows, moved_out_rows = self.get_roster_rows(clase)
        valid_states = {choice[0] for choice in ClaseAsistencia.ESTADO_CHOICES}
        registrado_por = self.get_docente()
        with transaction.atomic():
            if moved_out_rows and not clase.asistencia_cerrada:
                ClaseAsistencia.objects.filter(
                    clase=clase,
                    estudiante_id__in=[row["asignacion"].estudiante_id for row in moved_out_rows],
                ).delete()
            for row in rows:
                asignacion = row["asignacion"]
                estado = request.POST.get(f"estado_{asignacion.pk}", "presente")
                if estado not in valid_states:
                    estado = "presente"
                observacion = (request.POST.get(f"observacion_{asignacion.pk}") or "").strip()
                defaults = {
                    "estado": estado,
                    "observacion": observacion,
                    "usuario_updated": request.user,
                }
                if registrado_por and not clase.asistencia_cerrada:
                    defaults["registrado_por"] = registrado_por
                ClaseAsistencia.objects.update_or_create(
                    clase=clase,
                    estudiante=asignacion.estudiante,
                    defaults=defaults,
                )
        messages.success(request, f"Asistencia guardada para {len(rows)} estudiante(s).")
        return redirect("academico:docente_clase_asistencia", pk=clase.pk)

    def ensure_attendance_date(self, request, clase):
        if clase.fecha == timezone.localdate():
            return None
        messages.error(request, "La asistencia solo se habilita el dia de la clase.")
        return redirect("academico:docente_asistencias")

    def handle_close(self, request, clase):
        if clase.asistencia_cerrada:
            messages.info(request, "La asistencia ya estaba cerrada.")
            return redirect("academico:docente_clase_asistencia", pk=clase.pk)
        rows, _ = self.get_roster_rows(clase)
        if not rows:
            messages.error(request, "No hay estudiantes para cerrar la asistencia.")
            return redirect("academico:docente_clase_asistencia", pk=clase.pk)
        saved_student_ids = set(ClaseAsistencia.objects.filter(clase=clase).values_list("estudiante_id", flat=True))
        pending_rows = [row for row in rows if row["asignacion"].estudiante_id not in saved_student_ids]
        if pending_rows:
            messages.error(request, "Guarda la asistencia antes de cerrarla.")
            return redirect("academico:docente_clase_asistencia", pk=clase.pk)
        clase.asistencia_cerrada = True
        clase.asistencia_cierre_automatico = False
        clase.asistencia_cerrada_por = self.get_docente()
        clase.fecha_cierre_asistencia = timezone.now()
        clase.save(update_fields=["asistencia_cerrada", "asistencia_cierre_automatico", "asistencia_cerrada_por", "fecha_cierre_asistencia"])
        messages.success(request, "Asistencia cerrada correctamente.")
        return redirect("academico:docente_clase_asistencia", pk=clase.pk)

    def get_context(self, clase):
        rows, moved_out_rows = self.get_roster_rows(clase)
        horario = clase.horario_aula_curso.horario_dia.horario
        has_saved_attendance = ClaseAsistencia.objects.filter(clase=clase).exists()
        can_edit_attendance = self.can_edit_attendance(clase)
        docente = self.get_docente()
        assigned_docente = bool(
            docente and Clase.objects.filter(pk=clase.pk).filter(docente_responsable_filter(docente)).exists()
        )
        return {
            "title": "Asistencia",
            "clase": clase,
            "horario": horario,
            "rows": rows,
            "moved_out_rows": moved_out_rows,
            "estado_choices": ClaseAsistencia.ESTADO_CHOICES,
            "total_estudiantes": len(rows),
            "can_edit_attendance": can_edit_attendance,
            "can_close_attendance": can_edit_attendance and not clase.asistencia_cerrada and bool(rows) and has_saved_attendance,
            "has_saved_attendance": has_saved_attendance,
            "planificacion_url": reverse_lazy("academico:docente_clase_planificar", kwargs={"pk": clase.pk}) if assigned_docente else None,
            "cancel_url": reverse_lazy("academico:docente_asistencias") if assigned_docente else reverse_lazy("academico:coordinacion_revision_asistencia"),
        }

    def get_roster_rows(self, clase, roster_data=None):
        if roster_data is None:
            base_asignaciones = list(
                GrupoEstudiante.objects.select_related("estudiante", "ficha_inscripcion", "grupo")
                .filter(
                    grupo=clase.materia_curso.grupo,
                    estudiante__activo=True,
                )
                .order_by("estudiante__apellido", "estudiante__nombre", "ficha_inscripcion__numero")
            )
            movimientos = list(
                ClaseEstudianteMovimiento.objects.select_related(
                    "asignacion__estudiante",
                    "asignacion__ficha_inscripcion",
                    "asignacion__grupo",
                    "clase_origen__materia_curso__materia",
                    "clase_origen__materia_curso__grupo",
                    "clase_origen__horario_aula_curso__aula_curso__aula",
                    "clase_origen__horario_aula_curso__horario_dia__horario",
                    "clase_destino__materia_curso__materia",
                    "clase_destino__materia_curso__grupo",
                    "clase_destino__horario_aula_curso__aula_curso__aula",
                    "clase_destino__horario_aula_curso__horario_dia__horario",
                )
                .filter(
                    activo=True,
                    asignacion__estudiante__activo=True,
                    fecha_inicio__lte=clase.fecha,
                )
                .filter(
                    Q(clase_origen__materia_curso=clase.materia_curso)
                    | Q(clase_destino__materia_curso=clase.materia_curso)
                )
            )
            attendance_by_student = {
                attendance.estudiante_id: attendance
                for attendance in ClaseAsistencia.objects.filter(clase=clase)
            }
        else:
            base_asignaciones = roster_data["assignments_by_group"].get(
                clase.materia_curso.grupo_id,
                (),
            )
            movimientos = [
                movimiento
                for movimiento in roster_data["movements_by_materia_curso"].get(
                    clase.materia_curso_id,
                    (),
                )
                if movimiento.fecha_inicio <= clase.fecha
            ]
            attendance_by_student = roster_data["attendance_by_class"].get(clase.pk, {})

        def assignment_belongs_to_class_date(asignacion):
            if asignacion.estudiante_id in attendance_by_student:
                return True
            if asignacion.fecha_fin and clase.fecha > asignacion.fecha_fin:
                return False
            if asignacion.fecha_asignacion != clase.fecha:
                return asignacion.fecha_asignacion < clase.fecha
            if clase.asistencia_cerrada and clase.fecha_cierre_asistencia:
                return asignacion.created_at <= clase.fecha_cierre_asistencia
            return True

        moved_out_by_assignment = {
            movimiento.asignacion_id: movimiento
            for movimiento in movimientos
            if (
                movimiento.clase_origen.materia_curso_id == clase.materia_curso_id
                and assignment_belongs_to_class_date(movimiento.asignacion)
            )
        }
        incoming_by_assignment = {
            movimiento.asignacion_id: movimiento
            for movimiento in movimientos
            if (
                movimiento.clase_destino.materia_curso_id == clase.materia_curso_id
                and assignment_belongs_to_class_date(movimiento.asignacion)
            )
        }
        visible_assignments_by_id = {
            asignacion.pk: asignacion
            for asignacion in base_asignaciones
            if (
                asignacion.pk not in moved_out_by_assignment
                and assignment_belongs_to_class_date(asignacion)
            )
        }
        visible_assignments_by_id.update(
            {
                movimiento.asignacion_id: movimiento.asignacion
                for movimiento in incoming_by_assignment.values()
            }
        )
        visible_assignments = sorted(
            visible_assignments_by_id.values(),
            key=lambda asignacion: (
                texto_orden(asignacion.estudiante.apellido),
                texto_orden(asignacion.estudiante.nombre),
                asignacion.ficha_inscripcion.numero or "",
            ),
        )
        rows = []
        for asignacion in visible_assignments:
            attendance = attendance_by_student.get(asignacion.estudiante_id)
            rows.append(
                {
                    "asignacion": asignacion,
                    "estudiante": asignacion.estudiante,
                    "ficha": asignacion.ficha_inscripcion,
                    "attendance": attendance,
                    "estado": attendance.estado if attendance else "presente",
                    "observacion": attendance.observacion if attendance else "",
                    "incoming": incoming_by_assignment.get(asignacion.pk),
                }
            )
        moved_out_rows = [
            {
                "movimiento": movimiento,
                "asignacion": movimiento.asignacion,
                "estudiante": movimiento.asignacion.estudiante,
                "destino_label": self.clase_label(movimiento.clase_destino),
            }
            for movimiento in moved_out_by_assignment.values()
        ]
        return rows, sorted(
            moved_out_rows,
            key=lambda row: (
                texto_orden(row["estudiante"].apellido),
                texto_orden(row["estudiante"].nombre),
            ),
        )

    @staticmethod
    def clase_label(clase):
        horario = clase.horario_aula_curso.horario_dia.horario
        return (
            f"{clase.fecha:%d/%m/%Y} - "
            f"{clase.horario_aula_curso.aula_curso.aula} - "
            f"{horario.hora_inicio:%H:%M}-{horario.hora_fin:%H:%M}"
        )


class CoordinacionRevisionAsistenciaView(CoordinacionRequiredMixin, View):
    permission_required = "academico.view_claseasistencia"
    permission_required_any = ("academico.edit_closed_claseasistencia",)
    template_name = "academico/coordinacion_revision_asistencia.html"
    status_filters = (
        {"key": "todas", "label": "Todas", "icon": "ri-list-check-3"},
        {"key": "pendientes", "label": "Pendientes", "icon": "ri-time-line"},
        {"key": "ausentes", "label": "Con ausentes", "icon": "ri-user-unfollow-line"},
        {"key": "observaciones", "label": "Observaciones", "icon": "ri-chat-3-line"},
        {"key": "cerradas", "label": "Cerradas", "icon": "ri-lock-2-line"},
    )
    attendance_state_labels = {**dict(ClaseAsistencia.ESTADO_CHOICES), "pendiente": "Pendiente"}

    def get(self, request):
        selected_grupo = self.get_selected_grupo()
        selected_docente = self.get_selected_docente()
        requested_estado = request.GET.get("estado", "")
        clases_queryset = self.get_clases_queryset()

        if selected_grupo:
            clases_queryset = clases_queryset.filter(materia_curso__grupo=selected_grupo)
        if selected_docente:
            clases_queryset = clases_queryset.filter(docente_responsable_filter(selected_docente))

        clases = list(clases_queryset.distinct())
        roster_data = self.get_roster_data(clases)
        cards = [self.build_attendance_card(clase, roster_data=roster_data) for clase in clases]
        stats = self.get_attendance_stats(cards)
        selected_estado = self.get_selected_filter(requested_estado)
        attendance_cards = self.filter_cards(cards, selected_estado)
        return render(
            request,
            self.template_name,
            {
                "title": "Revision de asistencia",
                "attendance_cards": attendance_cards,
                "attendance_stats": stats,
                "grupos": Curso.objects.filter(activo=True).order_by("nombre"),
                "docentes": Partner.objects.filter(es_docente=True, activo=True).order_by("nombre"),
                "selected_grupo": selected_grupo,
                "selected_grupo_id": str(selected_grupo.pk) if selected_grupo else "",
                "selected_docente": selected_docente,
                "selected_docente_id": str(selected_docente.pk) if selected_docente else "",
                "selected_estado": selected_estado,
                "selected_estado_label": self.get_filter_label(selected_estado),
                "taken_filter_url": self.get_filter_url("tomadas", selected_grupo, selected_docente),
                "status_tabs": self.get_status_tabs(selected_estado, selected_grupo, selected_docente, stats),
            },
        )

    def get_clases_queryset(self):
        clases = (
            Clase.objects.select_related(
                "materia_curso__materia",
                "materia_curso__grupo",
                "docente",
                "asistencia_cerrada_por",
                "horario_aula_curso__aula_curso__aula",
                "horario_aula_curso__horario_dia__horario",
            )
            .prefetch_related(
                Prefetch(
                    "materia_curso__profesor_materia_cursos",
                    queryset=ProfesorMateriaCurso.objects.filter(
                        auto_generada_por_clases=False,
                    ).select_related("partner"),
                )
            )
            .order_by("fecha", "horario_aula_curso__horario_dia__horario__hora_inicio", "materia_curso__grupo__nombre")
        )
        request = getattr(self, "request", None)
        user = getattr(request, "user", None)
        if user is not None and not user.has_perm("academico.view_claseasistencia"):
            clases = clases.filter(asistencia_cerrada=True)
        return clases

    def get_selected_grupo(self):
        grupo_id = self.request.GET.get("grupo") or ""
        if not grupo_id:
            return None
        try:
            return Curso.objects.filter(pk=grupo_id, activo=True).first()
        except (TypeError, ValueError):
            return None

    def get_selected_docente(self):
        docente_id = self.request.GET.get("docente") or ""
        if not docente_id:
            return None
        try:
            return Partner.objects.filter(pk=docente_id, es_docente=True, activo=True).first()
        except (TypeError, ValueError):
            return None

    def get_roster_data(self, clases):
        assignments_by_group = defaultdict(list)
        movements_by_materia_curso = defaultdict(list)
        attendance_by_class = defaultdict(dict)
        if not clases:
            return {
                "assignments_by_group": assignments_by_group,
                "movements_by_materia_curso": movements_by_materia_curso,
                "attendance_by_class": attendance_by_class,
            }

        group_ids = {clase.materia_curso.grupo_id for clase in clases}
        materia_curso_ids = {clase.materia_curso_id for clase in clases}
        clase_ids = [clase.pk for clase in clases]
        latest_date = max(clase.fecha for clase in clases)

        assignments = (
            GrupoEstudiante.objects.select_related("estudiante", "ficha_inscripcion", "grupo")
            .filter(
                grupo_id__in=group_ids,
                estudiante__activo=True,
            )
            .order_by("estudiante__apellido", "estudiante__nombre", "ficha_inscripcion__numero")
        )
        for assignment in assignments:
            assignments_by_group[assignment.grupo_id].append(assignment)

        movements = (
            ClaseEstudianteMovimiento.objects.select_related(
                "asignacion__estudiante",
                "asignacion__ficha_inscripcion",
                "asignacion__grupo",
                "clase_origen__materia_curso__materia",
                "clase_origen__materia_curso__grupo",
                "clase_origen__horario_aula_curso__aula_curso__aula",
                "clase_origen__horario_aula_curso__horario_dia__horario",
                "clase_destino__materia_curso__materia",
                "clase_destino__materia_curso__grupo",
                "clase_destino__horario_aula_curso__aula_curso__aula",
                "clase_destino__horario_aula_curso__horario_dia__horario",
            )
            .filter(
                activo=True,
                asignacion__estudiante__activo=True,
                fecha_inicio__lte=latest_date,
            )
            .filter(
                Q(clase_origen__materia_curso_id__in=materia_curso_ids)
                | Q(clase_destino__materia_curso_id__in=materia_curso_ids)
            )
        )
        for movement in movements:
            origin_id = movement.clase_origen.materia_curso_id
            destination_id = movement.clase_destino.materia_curso_id
            if origin_id in materia_curso_ids:
                movements_by_materia_curso[origin_id].append(movement)
            if destination_id in materia_curso_ids and destination_id != origin_id:
                movements_by_materia_curso[destination_id].append(movement)

        attendances = ClaseAsistencia.objects.filter(clase_id__in=clase_ids).order_by()
        for attendance in attendances:
            attendance_by_class[attendance.clase_id][attendance.estudiante_id] = attendance

        return {
            "assignments_by_group": assignments_by_group,
            "movements_by_materia_curso": movements_by_materia_curso,
            "attendance_by_class": attendance_by_class,
        }

    def build_attendance_card(self, clase, roster_data=None):
        rows, moved_out_rows = DocenteClaseAsistenciaView().get_roster_rows(clase, roster_data=roster_data)
        horario = clase.horario_aula_curso.horario_dia.horario
        counts = {key: 0 for key, _ in ClaseAsistencia.ESTADO_CHOICES}
        counts["pendiente"] = 0
        fichas = []
        observation_rows = []
        for row in rows:
            attendance = row["attendance"]
            estado = attendance.estado if attendance else "pendiente"
            counts[estado] = counts.get(estado, 0) + 1
            observacion = row["observacion"] or ""
            ficha_row = {
                "ficha": row["ficha"],
                "estudiante": row["estudiante"],
                "estudiante_apellidos_nombres": apellidos_nombres(row["estudiante"]),
                "estado": estado,
                "estado_label": self.attendance_state_labels.get(estado, estado),
                "observacion": observacion,
                "incoming": row["incoming"],
            }
            fichas.append(ficha_row)
            if observacion:
                observation_rows.append(ficha_row)

        for row in moved_out_rows:
            row["estudiante_apellidos_nombres"] = apellidos_nombres(row["estudiante"])

        pending_count = counts.get("pendiente", 0)
        saved_count = len(rows) - pending_count
        status_key, status_label = self.get_card_status(clase, len(rows), pending_count)
        return {
            "clase": clase,
            "horario": horario,
            "grupo": clase.materia_curso.grupo,
            "materia": clase.materia_curso.materia,
            "aula": clase.horario_aula_curso.aula_curso.aula,
            "docentes": get_clase_docentes(clase),
            "counts": counts,
            "count_items": self.get_count_items(counts),
            "fichas": fichas,
            "moved_out_rows": moved_out_rows,
            "observation_rows": observation_rows,
            "observation_count": len(observation_rows),
            "total_estudiantes": len(rows),
            "saved_count": saved_count,
            "pending_count": pending_count,
            "status_key": status_key,
            "status_label": status_label,
            "is_today": clase.fecha == timezone.localdate(),
            "report_url": reverse_lazy("academico:coordinacion_reporte_asistencia_clase", kwargs={"pk": clase.pk}),
        }

    def get_count_items(self, counts):
        return (
            {"key": "presente", "label": "Presentes", "count": counts.get("presente", 0), "icon": "ri-user-follow-line"},
            {"key": "ausente", "label": "Ausentes", "count": counts.get("ausente", 0), "icon": "ri-user-unfollow-line"},
            {"key": "atraso", "label": "Atrasos", "count": counts.get("atraso", 0), "icon": "ri-time-line"},
            {"key": "justificado", "label": "Justificados", "count": counts.get("justificado", 0), "icon": "ri-file-check-line"},
            {"key": "pendiente", "label": "Pendientes", "count": counts.get("pendiente", 0), "icon": "ri-checkbox-blank-circle-line"},
        )

    def get_card_status(self, clase, total_estudiantes, pending_count):
        if not total_estudiantes:
            return "sin-estudiantes", "Sin estudiantes"
        if pending_count:
            return "pendiente", "Pendiente"
        return "completa", "Completa"

    def get_attendance_stats(self, cards):
        stats = {
            "total": len(cards),
            "estudiantes": 0,
            "presentes": 0,
            "ausentes": 0,
            "atrasos": 0,
            "justificados": 0,
            "pendientes_registro": 0,
            "observaciones": 0,
            "cerradas": 0,
            "clases_pendientes": 0,
            "clases_completas": 0,
            "con_ausentes": 0,
            "con_observaciones": 0,
        }
        for card in cards:
            counts = card["counts"]
            stats["estudiantes"] += card["total_estudiantes"]
            stats["presentes"] += counts.get("presente", 0)
            stats["ausentes"] += counts.get("ausente", 0)
            stats["atrasos"] += counts.get("atraso", 0)
            stats["justificados"] += counts.get("justificado", 0)
            stats["pendientes_registro"] += card["pending_count"]
            stats["observaciones"] += card["observation_count"]
            if card["clase"].asistencia_cerrada:
                stats["cerradas"] += 1
            if card["pending_count"]:
                stats["clases_pendientes"] += 1
            if card["status_key"] == "completa":
                stats["clases_completas"] += 1
            if counts.get("ausente", 0):
                stats["con_ausentes"] += 1
            if card["observation_count"]:
                stats["con_observaciones"] += 1
        return stats

    def get_selected_filter(self, requested_filter):
        valid_filters = {item["key"] for item in self.status_filters} | {"tomadas"}
        return requested_filter if requested_filter in valid_filters else "todas"

    def get_filter_label(self, selected_filter):
        if selected_filter == "tomadas":
            return "Asistencias tomadas"
        filter_item = next((item for item in self.status_filters if item["key"] == selected_filter), None)
        return filter_item["label"] if filter_item else ""

    def get_filter_url(self, selected_filter, selected_grupo, selected_docente):
        params = {"estado": selected_filter}
        if selected_grupo:
            params["grupo"] = selected_grupo.pk
        if selected_docente:
            params["docente"] = selected_docente.pk
        return f"{reverse_lazy('academico:coordinacion_revision_asistencia')}?{urlencode(params)}"

    def get_status_tabs(self, selected_filter, selected_grupo, selected_docente, stats):
        count_map = {
            "todas": stats["total"],
            "pendientes": stats["clases_pendientes"],
            "ausentes": stats["con_ausentes"],
            "observaciones": stats["con_observaciones"],
            "cerradas": stats["cerradas"],
        }
        tabs = []
        for item in self.status_filters:
            tabs.append(
                {
                    **item,
                    "count": count_map.get(item["key"], 0),
                    "url": self.get_filter_url(item["key"], selected_grupo, selected_docente),
                    "is_active": item["key"] == selected_filter,
                }
            )
        return tabs

    def filter_cards(self, cards, selected_filter):
        if selected_filter == "tomadas":
            return [card for card in cards if card["status_key"] == "completa"]
        if selected_filter == "pendientes":
            return [card for card in cards if card["pending_count"]]
        if selected_filter == "ausentes":
            return [card for card in cards if card["counts"].get("ausente", 0)]
        if selected_filter == "observaciones":
            return [card for card in cards if card["observation_count"]]
        if selected_filter == "cerradas":
            return [card for card in cards if card["clase"].asistencia_cerrada]
        return cards


class CoordinacionReporteAsistenciaClaseView(CoordinacionRevisionAsistenciaView):
    template_name = "academico/coordinacion_reporte_asistencia_clase.html"

    def get(self, request, pk):
        clase = self.get_clase()
        card = self.build_attendance_card(clase)
        return render(
            request,
            self.template_name,
            {
                "title": "Reporte de asistencia",
                "card": card,
                "clase": clase,
                "list_url": reverse_lazy("academico:coordinacion_revision_asistencia"),
                "can_edit_closed_attendance": clase.asistencia_cerrada and request.user.has_perm("academico.edit_closed_claseasistencia"),
            },
        )

    def get_clase(self):
        return get_object_or_404(
            self.get_clases_queryset().prefetch_related(
                Prefetch("asistencias_clase", queryset=ClaseAsistencia.objects.select_related("estudiante", "registrado_por")),
            ),
            pk=self.kwargs["pk"],
        )


class CoordinacionReporteAsistenciaAlumnoView(CoordinacionRequiredMixin, View):
    permission_required = "academico.view_claseasistencia"
    template_name = "academico/coordinacion_reporte_asistencia_alumno.html"
    attendance_state_labels = {**dict(ClaseAsistencia.ESTADO_CHOICES), "pendiente": "Pendiente"}

    def get(self, request):
        context = self.get_context()
        if request.GET.get("export") == "excel":
            if not context["selected_estudiante"]:
                messages.error(request, "Selecciona un alumno para exportar el reporte.")
                return redirect("academico:coordinacion_reporte_asistencia_alumno")
            return self.export_excel(context)
        return render(request, self.template_name, context)

    def get_context(self):
        selected_grupo = self.get_selected_grupo()
        selected_estudiante = self.get_selected_estudiante(selected_grupo)
        fecha_desde, desde_value = self.get_date_value("desde")
        fecha_hasta, hasta_value = self.get_date_value("hasta")
        if fecha_desde and fecha_hasta and fecha_desde > fecha_hasta:
            fecha_desde, fecha_hasta = fecha_hasta, fecha_desde
            desde_value, hasta_value = hasta_value, desde_value

        rows = []
        if selected_estudiante:
            rows = self.get_attendance_rows(selected_estudiante, selected_grupo, fecha_desde, fecha_hasta)
        stats = self.get_stats(rows)
        return {
            "title": "Reporte de asistencia del alumno",
            "grupos": Curso.objects.filter(activo=True).order_by("nombre"),
            "estudiantes": self.get_students_queryset(selected_grupo),
            "selected_grupo": selected_grupo,
            "selected_grupo_id": str(selected_grupo.pk) if selected_grupo else "",
            "selected_estudiante": selected_estudiante,
            "selected_estudiante_id": str(selected_estudiante.pk) if selected_estudiante else "",
            "desde_value": desde_value,
            "hasta_value": hasta_value,
            "rows": rows,
            "stats": stats,
            "count_items": self.get_count_items(stats),
            "export_url": self.get_export_url(selected_grupo, selected_estudiante, desde_value, hasta_value),
        }

    def get_selected_grupo(self):
        grupo_id = self.request.GET.get("grupo") or ""
        if not grupo_id:
            return None
        try:
            return Curso.objects.filter(pk=grupo_id, activo=True).first()
        except (TypeError, ValueError):
            return None

    def get_selected_estudiante(self, selected_grupo=None):
        estudiante_id = self.request.GET.get("estudiante") or ""
        if not estudiante_id:
            return None
        queryset = Partner.objects.filter(pk=estudiante_id, es_estudiante=True, activo=True)
        if selected_grupo:
            queryset = queryset.filter(grupo_asignaciones__grupo=selected_grupo)
        return queryset.distinct().first()

    def get_students_queryset(self, selected_grupo=None):
        queryset = Partner.objects.filter(
            es_estudiante=True,
            activo=True,
            grupo_asignaciones__isnull=False,
        )
        if selected_grupo:
            queryset = queryset.filter(grupo_asignaciones__grupo=selected_grupo)
        return queryset.distinct().order_by("nombre", "identificacion")

    def get_date_value(self, field_name):
        value = (self.request.GET.get(field_name) or "").strip()
        if not value:
            return None, ""
        try:
            return date.fromisoformat(value), value
        except ValueError:
            return None, ""

    def get_attendance_rows(self, estudiante, selected_grupo=None, fecha_desde=None, fecha_hasta=None):
        assignments = list(
            GrupoEstudiante.objects.select_related("grupo", "ficha_inscripcion", "estudiante")
            .filter(estudiante=estudiante)
            .order_by("fecha_asignacion", "grupo__nombre")
        )
        if selected_grupo:
            assignments = [assignment for assignment in assignments if assignment.grupo_id == selected_grupo.pk]
        if not assignments:
            return []

        group_ids = {assignment.grupo_id for assignment in assignments}
        movements = ClaseEstudianteMovimiento.objects.filter(asignacion__in=assignments, activo=True)
        destination_materia_curso_ids = set(movements.values_list("clase_destino__materia_curso_id", flat=True))
        recorded_attendance_filter = Q(asistencias_clase__estudiante=estudiante)
        if selected_grupo:
            recorded_attendance_filter &= Q(materia_curso__grupo=selected_grupo)
        clase_filter = Q(materia_curso__grupo_id__in=group_ids) | recorded_attendance_filter
        if destination_materia_curso_ids:
            clase_filter |= Q(materia_curso_id__in=destination_materia_curso_ids)

        clases = (
            Clase.objects.select_related(
                "materia_curso__materia",
                "materia_curso__grupo",
                "docente",
                "horario_aula_curso__aula_curso__aula",
                "horario_aula_curso__horario_dia__horario",
            )
            .prefetch_related(
                "materia_curso__profesor_materia_cursos__partner",
                Prefetch(
                    "asistencias_clase",
                    queryset=ClaseAsistencia.objects.filter(estudiante=estudiante),
                    to_attr="selected_student_attendance",
                ),
            )
            .filter(clase_filter)
            .distinct()
        )
        if fecha_desde:
            clases = clases.filter(fecha__gte=fecha_desde)
        if fecha_hasta:
            clases = clases.filter(fecha__lte=fecha_hasta)

        roster_view = DocenteClaseAsistenciaView()
        report_rows = []
        for clase in clases.order_by("fecha", "horario_aula_curso__horario_dia__horario__hora_inicio", "materia_curso__materia__nombre"):
            roster_rows, _ = roster_view.get_roster_rows(clase)
            student_row = next((row for row in roster_rows if row["estudiante"].pk == estudiante.pk), None)
            if not student_row and clase.selected_student_attendance:
                student_row = {
                    "asignacion": None,
                    "attendance": clase.selected_student_attendance[0],
                    "incoming": None,
                }
            if not student_row:
                continue
            asignacion = student_row["asignacion"]
            if asignacion and asignacion.fecha_asignacion and asignacion.fecha_asignacion > clase.fecha:
                continue
            report_rows.append(self.build_attendance_row(clase, student_row))
        return report_rows

    def build_attendance_row(self, clase, student_row):
        horario = clase.horario_aula_curso.horario_dia.horario
        attendance = student_row["attendance"]
        estado = attendance.estado if attendance else "pendiente"
        docentes = get_clase_docentes(clase)
        return {
            "clase": clase,
            "fecha": clase.fecha,
            "materia": clase.materia_curso.materia,
            "grupo": clase.materia_curso.grupo,
            "aula": clase.horario_aula_curso.aula_curso.aula,
            "horario": horario,
            "docente_label": ", ".join(docente.nombre for docente in docentes) if docentes else "Sin docente asignado",
            "estado": estado,
            "estado_label": self.attendance_state_labels.get(estado, estado),
            "observacion": (attendance.observacion or "") if attendance else "",
            "registrado_por": attendance.registrado_por if attendance else None,
            "registrado_en": attendance.updated_at if attendance else None,
            "asistencia_cerrada": clase.asistencia_cerrada,
            "incoming": student_row["incoming"],
        }

    def get_stats(self, rows):
        stats = {
            "total": len(rows),
            "presente": 0,
            "ausente": 0,
            "atraso": 0,
            "justificado": 0,
            "pendiente": 0,
            "observaciones": 0,
        }
        for row in rows:
            stats[row["estado"]] = stats.get(row["estado"], 0) + 1
            if row["observacion"]:
                stats["observaciones"] += 1
        stats["registradas"] = stats["total"] - stats["pendiente"]
        return stats

    def get_count_items(self, stats):
        return (
            {"key": "total", "label": "Clases", "count": stats["total"], "icon": "ri-calendar-check-line"},
            {"key": "presente", "label": "Presentes", "count": stats["presente"], "icon": "ri-user-follow-line"},
            {"key": "ausente", "label": "Ausentes", "count": stats["ausente"], "icon": "ri-user-unfollow-line"},
            {"key": "atraso", "label": "Atrasos", "count": stats["atraso"], "icon": "ri-time-line"},
            {"key": "justificado", "label": "Justificados", "count": stats["justificado"], "icon": "ri-file-check-line"},
            {"key": "pendiente", "label": "Pendientes", "count": stats["pendiente"], "icon": "ri-checkbox-blank-circle-line"},
            {"key": "observaciones", "label": "Observaciones", "count": stats["observaciones"], "icon": "ri-chat-3-line"},
        )

    def get_export_url(self, selected_grupo, selected_estudiante, desde_value, hasta_value):
        if not selected_estudiante:
            return ""
        params = {"estudiante": selected_estudiante.pk, "export": "excel"}
        if selected_grupo:
            params["grupo"] = selected_grupo.pk
        if desde_value:
            params["desde"] = desde_value
        if hasta_value:
            params["hasta"] = hasta_value
        return f"{reverse_lazy('academico:coordinacion_reporte_asistencia_alumno')}?{urlencode(params)}"

    def export_excel(self, context):
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = safe_sheet_title("Asistencia alumno")
        self.write_excel_sheet(sheet, context)

        output = BytesIO()
        workbook.save(output)
        output.seek(0)
        estudiante = context["selected_estudiante"]
        filename = f"asistencia_{estudiante.identificacion or estudiante.pk}.xlsx"
        response = HttpResponse(
            output.getvalue(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response

    def write_excel_sheet(self, sheet, context):
        estudiante = context["selected_estudiante"]
        selected_grupo = context["selected_grupo"]
        rows = context["rows"]
        stats = context["stats"]
        title_fill = PatternFill("solid", fgColor="DCEBFF")
        header_fill = PatternFill("solid", fgColor="0F766E")
        label_fill = PatternFill("solid", fgColor="F1F5F9")
        thin = Side(style="thin", color="D7DEE8")
        border = Border(left=thin, right=thin, top=thin, bottom=thin)
        center = Alignment(horizontal="center", vertical="center", wrap_text=True)
        left = Alignment(horizontal="left", vertical="top", wrap_text=True)

        sheet.merge_cells(start_row=1, start_column=1, end_row=1, end_column=9)
        title_cell = sheet.cell(row=1, column=1, value="Reporte de asistencia del alumno")
        title_cell.font = Font(bold=True, size=14, color="111827")
        title_cell.fill = title_fill
        title_cell.alignment = center

        info_rows = [
            ("Alumno", estudiante.nombre),
            ("Identificacion", estudiante.identificacion or ""),
            ("Grupo", selected_grupo.nombre if selected_grupo else "Todos los grupos"),
            ("Rango", self.get_range_label(context["desde_value"], context["hasta_value"])),
            ("Generado", timezone.localtime(timezone.now()).strftime("%d/%m/%Y %H:%M")),
        ]
        current_row = 3
        for label, value in info_rows:
            sheet.cell(row=current_row, column=1, value=label)
            sheet.cell(row=current_row, column=2, value=value)
            sheet.cell(row=current_row, column=1).font = Font(bold=True, color="334155")
            sheet.cell(row=current_row, column=1).fill = label_fill
            sheet.cell(row=current_row, column=1).border = border
            sheet.cell(row=current_row, column=2).border = border
            current_row += 1

        current_row += 1
        summary = [
            ("Clases", stats["total"]),
            ("Presentes", stats["presente"]),
            ("Ausentes", stats["ausente"]),
            ("Atrasos", stats["atraso"]),
            ("Justificados", stats["justificado"]),
            ("Pendientes", stats["pendiente"]),
            ("Observaciones", stats["observaciones"]),
        ]
        for col, (label, value) in enumerate(summary, start=1):
            label_cell = sheet.cell(row=current_row, column=col, value=label)
            value_cell = sheet.cell(row=current_row + 1, column=col, value=value)
            label_cell.font = Font(bold=True, color="FFFFFF")
            label_cell.fill = header_fill
            value_cell.font = Font(bold=True, size=13, color="111827")
            value_cell.fill = label_fill
            label_cell.alignment = center
            value_cell.alignment = center
            label_cell.border = border
            value_cell.border = border

        current_row += 4
        headers = ["Fecha", "Materia", "Grupo", "Aula", "Horario", "Docente", "Asistencia", "Observacion", "Cierre"]
        for col, header in enumerate(headers, start=1):
            cell = sheet.cell(row=current_row, column=col, value=header)
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = header_fill
            cell.alignment = center
            cell.border = border

        current_row += 1
        if rows:
            for row in rows:
                values = [
                    row["fecha"].strftime("%d/%m/%Y"),
                    row["materia"].nombre,
                    row["grupo"].nombre,
                    str(row["aula"]),
                    f"{row['horario'].hora_inicio:%H:%M} - {row['horario'].hora_fin:%H:%M}",
                    row["docente_label"],
                    row["estado_label"],
                    row["observacion"] or "Sin observacion",
                    "Cerrada" if row["asistencia_cerrada"] else "Abierta",
                ]
                for col, value in enumerate(values, start=1):
                    cell = sheet.cell(row=current_row, column=col, value=value)
                    cell.border = border
                    cell.alignment = left if col in {2, 6, 8} else center
                current_row += 1
        else:
            sheet.merge_cells(start_row=current_row, start_column=1, end_row=current_row, end_column=9)
            cell = sheet.cell(row=current_row, column=1, value="Sin asistencias para el filtro seleccionado.")
            cell.alignment = center
            cell.border = border

        widths = [14, 30, 22, 18, 16, 28, 16, 42, 14]
        for col, width in enumerate(widths, start=1):
            sheet.column_dimensions[get_column_letter(col)].width = width
        sheet.freeze_panes = "A12"

    def get_range_label(self, desde_value, hasta_value):
        if desde_value and hasta_value:
            return f"{desde_value} a {hasta_value}"
        if desde_value:
            return f"Desde {desde_value}"
        if hasta_value:
            return f"Hasta {hasta_value}"
        return "Todas las fechas"


class EstudianteReporteAsistenciaImprimirView(CoordinacionRequiredMixin, View):
    permission_required = "academico.view_claseasistencia"
    template_name = "academico/coordinacion_reporte_asistencia_alumno_imprimir.html"
    attendance_state_labels = {**dict(ClaseAsistencia.ESTADO_CHOICES), "pendiente": "Pendiente"}

    def get(self, request, estudiante_pk):
        estudiante = self.get_estudiante(estudiante_pk)
        from .moodle import MoodleError
        from .moodle_grades import sync_student_grades

        try:
            sync_student_grades(estudiante)
        except MoodleError as exc:
            messages.warning(
                request,
                f"No se pudieron actualizar las calificaciones. Se muestran los últimos datos guardados. {exc}",
            )
        return render(request, self.template_name, self.get_context(estudiante.pk))

    def get_estudiante(self, estudiante_pk):
        return get_object_or_404(
            Partner.objects.filter(es_estudiante=True, activo=True),
            pk=estudiante_pk,
        )

    def get_context(self, estudiante_pk):
        estudiante = self.get_estudiante(estudiante_pk)
        report_date = timezone.localdate()
        rows, assignments = self.get_attendance_rows(estudiante, report_date)
        stats = self.get_stats(rows)
        group_label = (
            ", ".join(sorted({assignment.grupo.nombre for assignment in assignments}))
            or "Sin grupo asignado"
        )
        grade_context = self.get_grade_context(estudiante)
        return {
            "title": "Reporte académico del alumno",
            "selected_estudiante": estudiante,
            "group_label": group_label,
            "report_date": report_date,
            "rows": rows,
            "stats": stats,
            "generated_at": timezone.localtime(timezone.now()),
            **grade_context,
        }

    def get_grade_context(self, estudiante):
        historical_group_ids = set(
            GrupoEstudiante.objects.filter(estudiante=estudiante)
            .exclude(estado="activo")
            .exclude(grupo_id__in=GrupoEstudiante.objects.filter(
                estudiante=estudiante, estado="activo"
            ).values("grupo_id"))
            .values_list("grupo_id", flat=True)
        )
        enrollments = list(
            MoodleMatricula.objects.filter(
                cuenta__persona=estudiante,
                rol="Alumno",
            )
            .filter(
                Q(confirmada=True)
                | Q(curso__materia_curso__grupo_id__in=historical_group_ids, calificaciones__isnull=False)
            )
            .distinct()
            .select_related(
                "curso__materia_curso__materia",
                "curso__materia_curso__grupo",
            )
            .prefetch_related(
                Prefetch(
                    "calificaciones",
                    queryset=MoodleCalificacion.objects.filter(
                        oculta=False,
                    ),
                    to_attr="calificaciones_visibles",
                )
            )
            .order_by("curso__materia_curso__materia__nombre", "curso__materia_curso__grupo__nombre")
        )
        grade_courses = []
        last_sync = None
        activity_count = 0
        graded_count = 0
        for enrollment in enrollments:
            historical = enrollment.curso.materia_curso.grupo_id in historical_group_ids
            grades = [
                grade for grade in enrollment.calificaciones_visibles
                if historical or grade.activa
            ]
            activities = [grade for grade in grades if grade.tipo == "mod"]
            course_total = next((grade for grade in grades if grade.tipo == "course"), None)
            if grades:
                enrollment_sync = max(grade.sincronizada_en for grade in grades)
                last_sync = max(filter(None, [last_sync, enrollment_sync]))
            activity_count += len(activities)
            graded_count += sum(
                1
                for grade in activities
                if grade.nota is not None or grade.nota_formateada not in {"", "-"}
            )
            grade_courses.append(
                {
                    "materia": enrollment.curso.materia_curso.materia,
                    "grupo": enrollment.curso.materia_curso.grupo,
                    "historical": historical,
                    "activities": activities,
                    "course_total": course_total,
                }
            )
        return {
            "grade_courses": grade_courses,
            "has_moodle_enrollments": bool(enrollments),
            "grade_activity_count": activity_count,
            "graded_activity_count": graded_count,
            "grades_synced_at": last_sync,
        }

    def get_attendance_rows(self, estudiante, report_date):
        assignments = list(
            GrupoEstudiante.objects.select_related("grupo", "ficha_inscripcion", "estudiante")
            .filter(estudiante=estudiante)
            .order_by("fecha_asignacion", "grupo__nombre")
        )
        if not assignments:
            return [], []

        group_ids = {assignment.grupo_id for assignment in assignments}
        movements = ClaseEstudianteMovimiento.objects.filter(asignacion__in=assignments, activo=True)
        destination_materia_curso_ids = set(movements.values_list("clase_destino__materia_curso_id", flat=True))
        clase_filter = Q(materia_curso__grupo_id__in=group_ids) | Q(
            asistencias_clase__estudiante=estudiante
        )
        if destination_materia_curso_ids:
            clase_filter |= Q(materia_curso_id__in=destination_materia_curso_ids)

        clases = (
            Clase.objects.select_related(
                "materia_curso__materia",
                "materia_curso__grupo",
                "docente",
                "horario_aula_curso__aula_curso__aula",
                "horario_aula_curso__horario_dia__horario",
            )
            .prefetch_related(
                "materia_curso__profesor_materia_cursos__partner",
                Prefetch(
                    "asistencias_clase",
                    queryset=ClaseAsistencia.objects.filter(estudiante=estudiante),
                    to_attr="selected_student_attendance",
                ),
            )
            .filter(clase_filter, fecha__lte=report_date)
            .distinct()
            .order_by(
                "fecha",
                "horario_aula_curso__horario_dia__horario__hora_inicio",
                "materia_curso__materia__nombre",
            )
        )

        roster_view = DocenteClaseAsistenciaView()
        report_rows = []
        for clase in clases:
            roster_rows, _ = roster_view.get_roster_rows(clase)
            student_row = next((row for row in roster_rows if row["estudiante"].pk == estudiante.pk), None)
            if not student_row and clase.selected_student_attendance:
                student_row = {
                    "asignacion": None,
                    "attendance": clase.selected_student_attendance[0],
                    "incoming": None,
                }
            if not student_row:
                continue
            asignacion = student_row["asignacion"]
            if asignacion and asignacion.fecha_asignacion and asignacion.fecha_asignacion > clase.fecha:
                continue
            report_rows.append(self.build_attendance_row(clase, student_row))
        return report_rows, assignments

    def build_attendance_row(self, clase, student_row):
        horario = clase.horario_aula_curso.horario_dia.horario
        attendance = student_row["attendance"]
        estado = attendance.estado if attendance else "pendiente"
        docentes = get_clase_docentes(clase)
        return {
            "fecha": clase.fecha,
            "materia": clase.materia_curso.materia,
            "grupo": clase.materia_curso.grupo,
            "aula": clase.horario_aula_curso.aula_curso.aula,
            "horario": horario,
            "docente_label": (
                ", ".join(docente.nombre for docente in docentes)
                if docentes
                else "Sin docente asignado"
            ),
            "estado": estado,
            "estado_label": self.attendance_state_labels.get(estado, estado),
            "observacion": (attendance.observacion or "") if attendance else "",
        }

    def get_stats(self, rows):
        stats = {
            "total": len(rows),
            "presente": 0,
            "ausente": 0,
            "atraso": 0,
            "justificado": 0,
            "pendiente": 0,
            "observaciones": 0,
        }
        for row in rows:
            stats[row["estado"]] = stats.get(row["estado"], 0) + 1
            if row["observacion"]:
                stats["observaciones"] += 1
        stats["registradas"] = stats["total"] - stats["pendiente"]
        return stats


class DocenteClasePlanificacionView(LoginRequiredMixin, View):
    template_name = "academico/docente_clase_planificacion.html"

    def get_clase(self):
        docente = getattr(self.request.user, "partner", None)
        if not docente or not docente.es_docente:
            return get_object_or_404(Clase.objects.none(), pk=self.kwargs["pk"])
        return get_object_or_404(
            Clase.objects.select_related(
                "materia_curso__materia",
                "materia_curso__grupo",
                "docente",
                "tema",
                "subtema",
                "horario_aula_curso__aula_curso__aula",
                "horario_aula_curso__horario_dia__horario",
            )
            .prefetch_related(
                "competencias",
                "estrategias",
                "recursos",
                "clase_temas__tema",
                "clase_subtemas__subtema",
                "clase_estrategias_orden__estrategia",
                Prefetch("clase_recursos", queryset=ClaseRecurso.objects.select_related("recurso")),
            )
            .filter(docente_responsable_filter(docente))
            .distinct(),
            pk=self.kwargs["pk"],
        )

    def get(self, request, pk):
        clase = self.get_clase()
        form = DocenteClasePlanificacionForm(
            instance=clase,
            clase=clase,
        )
        topic_initial = self.get_topic_initial_from_request(clase)
        if topic_initial:
            form.initial.update(topic_initial)
        return render(request, self.template_name, self.get_context(form, clase))

    def post(self, request, pk):
        clase = self.get_clase()
        action = request.POST.get("plan_action", "send")
        form = DocenteClasePlanificacionForm(
            request.POST,
            request.FILES,
            instance=clase,
            clase=clase,
        )
        if action not in {"draft", "send"}:
            messages.error(request, "Accion no valida.")
            return render(request, self.template_name, self.get_context(form, clase))
        if clase.estado_planificacion == "aprobada":
            messages.error(request, "La planificacion aprobada no se puede editar desde el perfil docente.")
            return render(request, self.template_name, self.get_context(form, clase))
        if form.is_valid():
            return_planificacion_tema = self.get_return_planificacion_tema(clase)
            new_existing_subtemas, new_subtema_names, subtema_error = self.resolve_class_new_subtemas(
                form.cleaned_data.get("temas_seleccionados") or [],
                clase,
            )
            if subtema_error:
                form.add_error("subtemas_seleccionados", subtema_error)
                return render(request, self.template_name, self.get_context(form, clase))
            if action == "send":
                ready_errors = self.get_ready_errors(form)
                if ready_errors:
                    for error in ready_errors:
                        form.add_error(None, error)
                    return render(request, self.template_name, self.get_context(form, clase))
            with transaction.atomic():
                clase = form.save()
                selected_temas = list(form.cleaned_data.get("temas_seleccionados") or [])
                created_subtemas = self.create_class_subtemas(
                    selected_temas[0] if len(selected_temas) == 1 else None,
                    new_subtema_names,
                )
                extra_subtemas = [*new_existing_subtemas, *created_subtemas]
                if extra_subtemas:
                    selected_subtemas = list(clase.get_subtemas_planificados())
                    selected_subtema_ids = {subtema.pk for subtema in selected_subtemas}
                    for subtema in extra_subtemas:
                        if subtema.pk not in selected_subtema_ids:
                            selected_subtemas.append(subtema)
                            selected_subtema_ids.add(subtema.pk)
                    clase.sync_subtemas_planificados(selected_subtemas)
                materia = clase.materia_curso.materia
                self.sync_tags(clase.competencias, Competencia, "competencias", materia)
                self.sync_tags(clase.estrategias, Estrategia, "estrategias", materia)
                recurso_ids, new_resources_by_index = self.sync_tags(
                    clase.recursos,
                    Recurso,
                    "recursos",
                    materia,
                )
                self.sync_resource_files(clase, recurso_ids, new_resources_by_index)
                if action == "send":
                    clase.estado_planificacion = "revision"
                    clase.notas_revision = ""
                    clase.observaciones_revision = {}
                    clase.revisado_por = None
                    clase.fecha_revision = None
                    clase.revision_tema_ok = False
                    clase.revision_detalle_ok = False
                    clase.revision_competencias_ok = False
                    clase.revision_estrategias_ok = False
                    clase.revision_recursos_ok = False
                    clase.save(update_fields=[
                        "estado_planificacion",
                        "notas_revision",
                        "observaciones_revision",
                        "revisado_por",
                        "fecha_revision",
                        "revision_tema_ok",
                        "revision_detalle_ok",
                        "revision_competencias_ok",
                        "revision_estrategias_ok",
                        "revision_recursos_ok",
                    ])
                elif clase.estado_planificacion == "revision":
                    clase.estado_planificacion = "pendiente"
                    clase.save(update_fields=["estado_planificacion"])
            if action == "draft":
                messages.success(request, "Borrador guardado correctamente.")
                class_url = reverse_lazy("academico:docente_clase_planificar", kwargs={"pk": clase.pk})
                return_planificacion_tema = self.get_return_planificacion_tema(clase)
                if return_planificacion_tema:
                    topic_url = reverse_lazy("academico:docente_tema_planificar", kwargs={"pk": return_planificacion_tema.pk})
                    return redirect(f"{topic_url}#clase-{clase.pk}")
                return redirect(class_url)
            messages.success(request, "Planificacion enviada a revision.")
            return_planificacion_tema = self.get_return_planificacion_tema(clase)
            if return_planificacion_tema:
                topic_url = reverse_lazy("academico:docente_tema_planificar", kwargs={"pk": return_planificacion_tema.pk})
                return redirect(f"{topic_url}#clase-{clase.pk}")
            return redirect("academico:docente_horarios")
        return render(request, self.template_name, self.get_context(form, clase))

    def get_topic_initial_from_request(self, clase):
        if clase.get_temas_planificados() or clase.estado_planificacion == "aprobada":
            return {}
        planificacion_tema = self.get_return_planificacion_tema(clase)
        tema = planificacion_tema.tema if planificacion_tema else None
        if not tema:
            tema_id = self.request.GET.get("tema") or self.request.GET.get("from_tema")
            if not str(tema_id or "").isdigit():
                return {}
            tema = Tema.objects.filter(pk=tema_id, planificacion__materia_curso=clase.materia_curso).first()
        if not tema:
            return {}
        initial = {"tema": tema.pk, "temas_seleccionados": [tema.pk]}
        subtema_ids = self.request.GET.getlist("subtema_ids")
        legacy_subtema_id = self.request.GET.get("subtema")
        if not subtema_ids and legacy_subtema_id:
            subtema_ids = [legacy_subtema_id]
        parsed_ids = []
        for subtema_id in subtema_ids:
            if str(subtema_id or "").isdigit():
                parsed_ids.append(int(subtema_id))
        if parsed_ids:
            subtemas = Subtema.objects.filter(pk__in=parsed_ids, tema=tema)
            subtemas_by_id = {subtema.pk: subtema for subtema in subtemas}
            selected = [subtemas_by_id[subtema_id] for subtema_id in parsed_ids if subtema_id in subtemas_by_id]
            if selected:
                initial["subtema"] = selected[0].pk
                initial["subtemas_seleccionados"] = [subtema.pk for subtema in selected]
        return initial

    def get_return_planificacion_tema(self, clase):
        docente = getattr(self.request.user, "partner", None)
        if not docente or not docente.es_docente:
            return None
        planificacion_tema_id = self.request.POST.get("from_planificacion_tema") or self.request.GET.get("from_planificacion_tema")
        queryset = PlanificacionTema.objects.select_related(
            "tema",
            "profesor_materia_curso__materia_curso",
        ).filter(
            profesor_materia_curso__partner=docente,
            profesor_materia_curso__materia_curso=clase.materia_curso,
        )
        if str(planificacion_tema_id or "").isdigit():
            planificacion_tema = queryset.filter(pk=planificacion_tema_id).first()
            if planificacion_tema:
                return planificacion_tema
        return_tema = self.get_return_tema(clase)
        if return_tema:
            planificacion_tema = queryset.filter(tema=return_tema).first()
            if planificacion_tema:
                return planificacion_tema
        if clase.tema_id:
            return queryset.filter(tema_id=clase.tema_id).first()
        return None

    def get_return_tema(self, clase):
        tema_id = self.request.POST.get("from_tema") or self.request.GET.get("from_tema")
        if not str(tema_id or "").isdigit():
            planificacion_tema_id = self.request.POST.get("from_planificacion_tema") or self.request.GET.get("from_planificacion_tema")
            if str(planificacion_tema_id or "").isdigit():
                planificacion_tema = PlanificacionTema.objects.select_related("tema").filter(
                    pk=planificacion_tema_id,
                    profesor_materia_curso__materia_curso=clase.materia_curso,
                ).first()
                if planificacion_tema:
                    return planificacion_tema.tema
            return None
        return Tema.objects.filter(pk=tema_id, planificacion__materia_curso=clase.materia_curso).first()

    def get_form_selected_subtema_ids(self, form, clase):
        values = []
        if form.is_bound:
            values = form.data.getlist("subtemas_seleccionados")
            if not values:
                values = form.data.getlist("subtema_ids")
            legacy_subtema_id = form.data.get("subtema")
            if not values and legacy_subtema_id:
                values = [legacy_subtema_id]
        else:
            initial = form.initial.get("subtemas_seleccionados") or []
            if initial:
                values = initial
            else:
                values = [subtema.pk for subtema in clase.get_subtemas_planificados()]
        selected = []
        for value in values:
            value = getattr(value, "pk", value)
            if str(value or "").isdigit():
                subtema_id = int(value)
                if subtema_id not in selected:
                    selected.append(subtema_id)
        return selected

    def get_form_selected_tema_ids(self, form, clase):
        if form.is_bound:
            values = form.data.getlist("temas_seleccionados")
            if not values and form.data.get("tema"):
                values = [form.data.get("tema")]
        else:
            values = form.initial.get("temas_seleccionados") or [
                tema.pk for tema in clase.get_temas_planificados()
            ]
        selected = []
        for value in values:
            value = getattr(value, "pk", value)
            if str(value or "").isdigit() and int(value) not in selected:
                selected.append(int(value))
        return selected

    def tema_requires_subtemas(self, tema):
        return bool(tema and tema.subtemas_planificacion.exists())

    def get_ready_errors(self, form):
        errors = []
        temas = list(form.cleaned_data.get("temas_seleccionados") or [])
        subtemas = list(form.cleaned_data.get("subtemas_seleccionados") or [])
        selected_subtema_tema_ids = {subtema.tema_id for subtema in subtemas}
        if not temas:
            errors.append("Selecciona el tema de la clase.")
        for tema in temas:
            has_new_subtemas = len(temas) == 1 and bool(self.get_new_subtema_names())
            if (
                self.tema_requires_subtemas(tema)
                and tema.pk not in selected_subtema_tema_ids
                and not has_new_subtemas
            ):
                errors.append(f"Selecciona al menos un subtema de {tema.nombre}.")
        if not self.post_has_tag_items("competencias"):
            errors.append("Selecciona o agrega al menos una competencia.")
        if not self.post_has_tag_items("estrategias"):
            errors.append("Selecciona o agrega al menos una estrategia.")
        if not self.post_has_tag_items("recursos"):
            errors.append("Selecciona o agrega al menos un recurso.")
        return errors

    def post_has_tag_items(self, prefix):
        return bool(self.get_selected_tag_ids(prefix) or self.get_new_tag_names(prefix))

    def parse_written_names(self, raw_value):
        names = []
        seen = set()
        for value in (raw_value or "").splitlines():
            name = " ".join(value.split())
            key = name.lower()
            if name and key not in seen:
                names.append(name)
                seen.add(key)
        return names

    def get_new_subtema_names(self):
        return self.parse_written_names(self.request.POST.get("subtemas_nuevos") or "")

    def resolve_class_new_subtemas(self, temas, clase):
        names = self.get_new_subtema_names()
        if not names:
            return [], [], ""
        temas = list(temas or [])
        if len(temas) != 1:
            return [], [], "Para crear subtemas nuevos selecciona un solo tema."
        tema = temas[0]
        existing_subtemas = []
        existing_ids = set()
        new_names = []
        for name in names:
            existing = Subtema.objects.filter(tema=tema, nombre__iexact=name).first()
            if existing:
                if existing.pk not in existing_ids:
                    existing_subtemas.append(existing)
                    existing_ids.add(existing.pk)
                continue
            new_names.append(name)
        return existing_subtemas, new_names, ""

    def create_class_subtemas(self, tema, names):
        if not tema or not names:
            return []
        next_order = (Subtema.objects.filter(tema=tema).aggregate(max_order=Max("orden"))["max_order"] or 0) + 1
        created = []
        for offset, name in enumerate(names):
            created.append(Subtema.objects.create(tema=tema, nombre=name, orden=next_order + offset))
        return created

    def get_selected_tag_ids(self, prefix):
        selected_ids = []
        for value in self.request.POST.getlist(f"{prefix}_existentes"):
            if str(value).isdigit() and int(value) not in selected_ids:
                selected_ids.append(int(value))
        return selected_ids

    def sync_tags(self, relation, model, prefix, materia):
        posted_ids = self.get_selected_tag_ids(prefix)
        selected_by_id = {
            item.pk: item
            for item in planning_catalog_queryset(model, materia).filter(pk__in=posted_ids)
        }
        selected_items = [selected_by_id[item_id] for item_id in posted_ids if item_id in selected_by_id]
        selected_ids = [item.pk for item in selected_items]
        for item in selected_items:
            item.materias.add(materia)
        new_items_by_index = {}
        for item in self.get_posted_new_tags(prefix):
            obj = get_or_create_planning_catalog_item(model, materia, item["nombre"])
            if obj.pk not in selected_ids:
                selected_ids.append(obj.pk)
            new_items_by_index[item["index"]] = obj
        relation.set(selected_ids)
        if prefix == "estrategias":
            relation.instance.sync_estrategias_orden(selected_ids)
        return selected_ids, new_items_by_index

    def sync_resource_files(self, clase, recurso_ids, new_resources_by_index):
        ClaseRecurso.objects.filter(clase=clase).exclude(recurso_id__in=recurso_ids).delete()
        for recurso_id in recurso_ids:
            clase_recurso, _ = ClaseRecurso.objects.get_or_create(clase=clase, recurso_id=recurso_id)
            uploaded = self.request.FILES.get(f"recurso_archivo_{recurso_id}")
            if uploaded:
                clase_recurso.archivo = uploaded
                clase_recurso.save(update_fields=["archivo"])
        for index, recurso in new_resources_by_index.items():
            uploaded = self.request.FILES.get(f"recursos-{index}-archivo")
            if uploaded:
                clase_recurso, _ = ClaseRecurso.objects.get_or_create(clase=clase, recurso=recurso)
                clase_recurso.archivo = uploaded
                clase_recurso.save(update_fields=["archivo"])

    def get_new_tag_names(self, prefix):
        return [item["nombre"] for item in self.get_posted_new_tags(prefix)]

    def get_posted_new_tags(self, prefix):
        try:
            total = int(self.request.POST.get(f"{prefix}-TOTAL_FORMS", 0))
        except (TypeError, ValueError):
            total = 0
        items = []
        for index in range(total):
            name = (self.request.POST.get(f"{prefix}-{index}-nombre") or "").strip()
            delete = self.request.POST.get(f"{prefix}-{index}-DELETE") == "on"
            if name and not delete:
                items.append({"index": index, "nombre": name})
        existing_names = {item["nombre"].lower() for item in items}
        for index, name in enumerate(self.parse_written_names(self.request.POST.get(f"{prefix}_nuevos") or "")):
            if name.lower() in existing_names:
                continue
            items.append({"index": f"typed-{index}", "nombre": name})
            existing_names.add(name.lower())
        return items

    def get_context(self, form, clase):
        horario = clase.horario_aula_curso.horario_dia.horario
        temas = Tema.objects.filter(planificacion__materia_curso=clase.materia_curso).prefetch_related(
            "subtemas_planificacion"
        ).order_by("orden", "nombre")
        subtemas_by_tema = {
            str(tema.pk): [
                {
                    "id": subtema.pk,
                    "nombre": subtema.nombre,
                    "available": True,
                }
                for subtema in tema.subtemas_planificacion.order_by("orden", "nombre")
            ]
            for tema in temas
        }
        observaciones = clase.observaciones_revision or {}
        clase_recursos_by_id = {
            item.recurso_id: item
            for item in clase.clase_recursos.select_related("recurso")
        }
        can_edit = clase.estado_planificacion != "aprobada"
        if not can_edit:
            for field in form.fields.values():
                field.widget.attrs["disabled"] = "disabled"
        planning_items = self.get_planning_items(clase, form)
        completed_planning_items = sum(1 for item in planning_items if item["done"])
        planning_progress = round((completed_planning_items / len(planning_items)) * 100) if planning_items else 0
        tag_groups = (
            self.build_tag_group(
                "Competencias",
                "competencias",
                planning_catalog_queryset(Competencia, clase.materia_curso.materia),
                set(clase.competencias.values_list("id", flat=True)),
                "Agregar competencia",
                "Nueva competencia",
                observaciones.get("competencias", ""),
                "ri-medal-line",
                "seleccionadas",
            ),
            self.build_tag_group(
                "Estrategias",
                "estrategias",
                planning_catalog_queryset(Estrategia, clase.materia_curso.materia),
                [item.pk for item in clase.get_estrategias_planificadas()],
                "Agregar estrategia",
                "Nueva estrategia",
                observaciones.get("estrategias", ""),
                "ri-route-line",
                "seleccionadas",
            ),
            self.build_tag_group(
                "Recursos",
                "recursos",
                planning_catalog_queryset(Recurso, clase.materia_curso.materia),
                set(clase.recursos.values_list("id", flat=True)),
                "Agregar recurso",
                "Nuevo recurso",
                observaciones.get("recursos", ""),
                "ri-attachment-2",
                "seleccionados",
                clase_recursos_by_id,
            ),
        )
        return_planificacion_tema = self.get_return_planificacion_tema(clase)
        return_tema = return_planificacion_tema.tema if return_planificacion_tema else self.get_return_tema(clase)
        cancel_url = reverse_lazy("academico:docente_horarios")
        if return_planificacion_tema:
            cancel_url = reverse_lazy("academico:docente_tema_planificar", kwargs={"pk": return_planificacion_tema.pk})
        return {
            "title": "Planificar clase",
            "form": form,
            "clase": clase,
            "horario": horario,
            "temas": temas,
            "selected_tema_ids_json": json.dumps(self.get_form_selected_tema_ids(form, clase)),
            "subtemas_by_tema_json": json.dumps(subtemas_by_tema),
            "selected_subtema_ids_json": json.dumps(self.get_form_selected_subtema_ids(form, clase)),
            "tag_groups": tag_groups,
            "clase_recursos_by_id": clase_recursos_by_id,
            "observaciones_revision": observaciones,
            "planning_items": planning_items,
            "planning_completed": completed_planning_items,
            "planning_total": len(planning_items),
            "planning_progress": planning_progress,
            "is_late": clase.fecha < timezone.localdate() and clase.estado_planificacion in {"pendiente", "rechazada"},
            "is_observed": clase.estado_planificacion == "rechazada",
            "is_submitted": clase.estado_planificacion == "revision",
            "can_edit": can_edit,
            "return_tema": return_tema,
            "return_planificacion_tema": return_planificacion_tema,
            "cancel_url": cancel_url,
            "attendance_url": reverse_lazy("academico:docente_clase_asistencia", kwargs={"pk": clase.pk}),
        }

    def get_planning_items(self, clase, form):
        if form.is_bound:
            tema_ids = {
                int(value) for value in form.data.getlist("temas_seleccionados")
                if str(value or "").isdigit()
            }
            if not tema_ids and str(form.data.get("tema") or "").isdigit():
                tema_ids.add(int(form.data["tema"]))
            subtema_tema_ids = set(Subtema.objects.filter(
                pk__in=[value for value in form.data.getlist("subtemas_seleccionados") if str(value).isdigit()]
            ).values_list("tema_id", flat=True))
            required_tema_ids = set(Tema.objects.filter(
                pk__in=tema_ids, subtemas_planificacion__isnull=False
            ).values_list("id", flat=True))
            tema_done = bool(tema_ids) and required_tema_ids.issubset(subtema_tema_ids)
            if self.get_new_subtema_names() and len(tema_ids) == 1:
                tema_done = True
            competencias_done = self.post_has_tag_items("competencias")
            estrategias_done = self.post_has_tag_items("estrategias")
            recursos_done = self.post_has_tag_items("recursos")
        else:
            subtemas = clase.get_subtemas_planificados()
            temas = clase.get_temas_planificados()
            selected_subtema_tema_ids = {subtema.tema_id for subtema in subtemas}
            tema_done = bool(temas) and all(
                tema.pk in selected_subtema_tema_ids or not tema.subtemas_planificacion.exists()
                for tema in temas
            )
            competencias_done = clase.competencias.exists()
            estrategias_done = clase.estrategias.exists()
            recursos_done = clase.recursos.exists()
        observaciones = clase.observaciones_revision or {}
        return [
            {"key": "tema", "label": "Tema", "done": tema_done, "note": observaciones.get("tema", "")},
            {"key": "competencias", "label": "Competencias", "done": competencias_done, "note": observaciones.get("competencias", "")},
            {"key": "estrategias", "label": "Estrategias", "done": estrategias_done, "note": observaciones.get("estrategias", "")},
            {"key": "recursos", "label": "Recursos", "done": recursos_done, "note": observaciones.get("recursos", "")},
        ]

    def build_tag_group(
        self,
        title,
        prefix,
        queryset,
        selected_ids,
        add_label,
        placeholder,
        revision_note,
        icon,
        count_label,
        clase_recursos_by_id=None,
    ):
        if self.request.method == "POST":
            selected_ids = self.get_selected_tag_ids(prefix)
        queryset = list(queryset)
        if prefix == "estrategias":
            strategy_order = {item_id: index for index, item_id in enumerate(selected_ids)}
            queryset.sort(
                key=lambda item: (
                    0 if item.pk in strategy_order else 1,
                    strategy_order.get(item.pk, 0),
                )
            )
        items = []
        for obj in queryset:
            clase_recurso = (clase_recursos_by_id or {}).get(obj.pk)
            file_meta = file_attachment_meta(clase_recurso.archivo) if clase_recurso else None
            items.append(
                {
                    "obj": obj,
                    "selected": obj.pk in selected_ids,
                    "clase_recurso": clase_recurso,
                    "file_meta": file_meta,
                }
            )
        return {
            "title": title,
            "prefix": prefix,
            "items": items,
            "selected_count": len(selected_ids),
            "add_label": add_label,
            "placeholder": placeholder,
            "revision_note": revision_note,
            "new_entries": self.get_posted_new_tags(prefix) if self.request.method == "POST" else [],
            "new_text": self.request.POST.get(f"{prefix}_nuevos", "") if self.request.method == "POST" else "",
            "icon": icon,
            "count_label": count_label,
        }


class DocenteBolsaRecursosView(LoginRequiredMixin, View):
    template_name = "academico/docente_bolsa_recursos.html"

    def get(self, request):
        if not request.user.has_perm("academico.access_bolsa_recursos"):
            raise PermissionDenied
        materias = Materia.objects.order_by("nombre")
        selected_materia_id = request.GET.get("materia", "")
        selected_materia = materias.filter(pk=selected_materia_id).first() if selected_materia_id.isdigit() else None
        recursos = (
            ClaseRecurso.objects.filter(clase__materia_curso__materia=selected_materia)
            .exclude(archivo__isnull=True)
            .exclude(archivo="")
            .select_related("recurso", "clase__materia_curso__materia", "clase__materia_curso__grupo")
            .order_by("-clase__fecha", "-pk")
        )
        search = request.GET.get("q", "").strip()
        if search:
            recursos = recursos.filter(Q(recurso__nombre__icontains=search) | Q(archivo__icontains=search))
        descargables = [item for item in recursos if item.archivo.storage.exists(item.archivo.name)]
        page = Paginator(descargables, 24).get_page(request.GET.get("page"))
        for item in page:
            item.file_meta = file_attachment_meta(item.archivo)
        query_params = {"materia": selected_materia_id, "q": search}
        return render(request, self.template_name, {
            "title": "Bolsa de recursos",
            "materias": materias,
            "selected_materia_id": selected_materia_id,
            "selected_materia": selected_materia,
            "search": search,
            "page_obj": page,
            "paginator": page.paginator,
            "pagination_query": urlencode({key: value for key, value in query_params.items() if value}),
        })


class DocenteBolsaRecursoArchivoView(LoginRequiredMixin, View):
    def get(self, request, pk):
        recurso = get_object_or_404(
            ClaseRecurso.objects.select_related("clase__materia_curso"),
            pk=pk,
            archivo__isnull=False,
        )
        can_review = request.user.has_perm("academico.review_planificacionclase")
        can_access_bag = request.user.has_perm("academico.access_bolsa_recursos")
        docente = getattr(request.user, "partner", None)
        can_access_own_class = bool(
            es_docente_activo(request.user)
            and Clase.objects.filter(pk=recurso.clase_id).filter(docente_responsable_filter(docente)).exists()
        )
        if not (can_review or can_access_bag or can_access_own_class):
            raise Http404
        if not recurso.archivo:
            raise Http404
        try:
            archivo = recurso.archivo.open("rb")
        except FileNotFoundError as exc:
            raise Http404 from exc
        response = FileResponse(
            archivo,
            as_attachment=request.GET.get("descargar") == "1",
            filename=file_attachment_meta(recurso.archivo)["filename"],
        )
        response["X-Content-Type-Options"] = "nosniff"
        response["Content-Security-Policy"] = "sandbox"
        response["Cache-Control"] = "private, no-store"
        return response


class CoordinacionRevisionPlanificacionesView(CoordinacionRequiredMixin, View):
    permission_required = "academico.review_planificacionclase"
    template_name = "academico/coordinacion_revision_planificaciones.html"
    status_filters = (
        {
            "key": "revision",
            "label": "Enviadas",
            "states": ("revision",),
            "icon": "ri-send-plane-line",
        },
        {
            "key": "pendiente",
            "label": "Sin enviar",
            "states": ("pendiente",),
            "icon": "ri-draft-line",
        },
        {
            "key": "atrasadas",
            "label": "Atrasadas",
            "states": None,
            "late": True,
            "icon": "ri-alarm-warning-line",
        },
        {
            "key": "rechazada",
            "label": "Observadas",
            "states": ("rechazada",),
            "icon": "ri-error-warning-line",
        },
        {
            "key": "aprobada",
            "label": "Aprobadas",
            "states": ("aprobada",),
            "icon": "ri-checkbox-circle-line",
        },
        {
            "key": "todas",
            "label": "Todas",
            "states": None,
            "icon": "ri-list-check-3",
        },
    )

    def get(self, request):
        estado = request.GET.get("estado", "")
        q = (request.GET.get("q") or "").strip()
        selected_docente = self.get_selected_docente()
        clases_queryset = self.get_clases_queryset()

        if selected_docente:
            clases_queryset = clases_queryset.filter(docente_responsable_filter(selected_docente))
        if q:
            clases_queryset = clases_queryset.filter(
                Q(materia_curso__materia__nombre__icontains=q)
                | Q(materia_curso__grupo__nombre__icontains=q)
                | Q(tema__nombre__icontains=q)
                | Q(subtema__nombre__icontains=q)
                | Q(clase_subtemas__subtema__nombre__icontains=q)
                | docente_responsable_search_filter(q)
            )
        clases = list(clases_queryset.distinct())
        stats = self.get_revision_stats(clases)
        selected_estado = self.get_selected_filter(estado, stats)
        revision_cards = [
            self.build_revision_card(clase, selected_docente)
            for clase in self.filter_clases(clases, selected_estado)
        ]
        docente_history = self.build_docente_history(clases, selected_docente)
        return render(
            request,
            self.template_name,
            {
                "title": "Revision de planificaciones",
                "clases": clases,
                "revision_cards": revision_cards,
                "revision_stats": stats,
                "docentes": Partner.objects.filter(es_docente=True, activo=True).order_by("nombre"),
                "selected_docente": selected_docente,
                "selected_docente_id": selected_docente.pk if selected_docente else "",
                "selected_estado_label": self.get_filter_label(selected_estado),
                "status_tabs": self.get_status_tabs(selected_estado, selected_docente, q, stats),
                "estado_choices": Clase.ESTADO_PLANIFICACION_CHOICES,
                "selected_estado": selected_estado,
                "search_query": q,
                "docente_history": docente_history,
                "unassigned_alert": clases_sin_docente_alert(),
            },
        )

    def get_clases_queryset(self):
        return (
            Clase.objects.select_related(
                "materia_curso__materia",
                "materia_curso__grupo",
                "docente",
                "tema",
                "subtema",
                "horario_aula_curso__aula_curso__aula",
                "horario_aula_curso__horario_dia__horario",
            )
            .prefetch_related(
                "competencias",
                "estrategias",
                "recursos",
                "materia_curso__profesor_materia_cursos__partner",
                "clase_temas__tema",
                "clase_subtemas__subtema",
            )
            .order_by("fecha", "horario_aula_curso__horario_dia__horario__hora_inicio", "materia_curso__grupo__nombre")
        )

    def get_selected_docente(self):
        docente_id = self.request.GET.get("docente") or ""
        if not docente_id:
            return None
        return Partner.objects.filter(pk=docente_id, es_docente=True, activo=True).first()

    def empty_revision_stats(self):
        return {
            "total": 0,
            "pendiente": 0,
            "revision": 0,
            "rechazada": 0,
            "aprobada": 0,
            "atrasadas": 0,
        }

    def get_revision_stats(self, clases):
        stats = self.empty_revision_stats()
        stats["total"] = len(clases)
        for clase in clases:
            if clase.estado_planificacion in stats:
                stats[clase.estado_planificacion] += 1
            if self.is_late(clase):
                stats["atrasadas"] += 1
        return stats

    def is_late(self, clase):
        return clase.fecha < timezone.localdate() and clase.estado_planificacion in {"pendiente", "rechazada"}

    def get_selected_filter(self, requested_filter, stats):
        valid_filters = {item["key"] for item in self.status_filters}
        if requested_filter in valid_filters:
            return requested_filter
        if stats["revision"]:
            return "revision"
        if stats["atrasadas"]:
            return "atrasadas"
        if stats["pendiente"]:
            return "pendiente"
        return "todas"

    def get_filter_label(self, selected_filter):
        filter_item = next((item for item in self.status_filters if item["key"] == selected_filter), None)
        return filter_item["label"] if filter_item else ""

    def get_status_tabs(self, selected_filter, selected_docente, q, stats):
        base_url = reverse_lazy("academico:coordinacion_revision_planificaciones")
        tabs = []
        for item in self.status_filters:
            if item.get("late"):
                count = stats["atrasadas"]
            elif item["states"] is None:
                count = stats["total"]
            else:
                count = sum(stats[state] for state in item["states"])
            params = {"estado": item["key"]}
            if selected_docente:
                params["docente"] = selected_docente.pk
            if q:
                params["q"] = q
            tabs.append(
                {
                    **item,
                    "count": count,
                    "url": f"{base_url}?{urlencode(params)}",
                    "is_active": item["key"] == selected_filter,
                }
            )
        return tabs

    def filter_clases(self, clases, selected_filter):
        filter_item = next((item for item in self.status_filters if item["key"] == selected_filter), None)
        if not filter_item or selected_filter == "todas":
            return clases
        if filter_item.get("late"):
            return [clase for clase in clases if self.is_late(clase)]
        allowed_states = set(filter_item["states"] or [])
        return [clase for clase in clases if clase.estado_planificacion in allowed_states]

    def build_revision_card(self, clase, selected_docente=None):
        horario = clase.horario_aula_curso.horario_dia.horario
        docentes = get_clase_docentes(clase)
        metric_docente = selected_docente if selected_docente in docentes else None
        competencias = list(clase.competencias.all())
        estrategias = clase.get_estrategias_planificadas()
        recursos = list(clase.recursos.all())
        subtemas = clase.get_subtemas_planificados()
        temas = clase.get_temas_planificados()
        selected_subtema_tema_ids = {subtema.tema_id for subtema in subtemas}
        topic_progress = topic_temario_progress(clase.materia_curso, clase.tema, metric_docente)
        materia_progress = materia_temario_progress(clase.materia_curso, metric_docente)
        observaciones = clase.observaciones_revision or {}
        steps = [
            {"label": "Tema", "done": bool(temas) and all(tema.pk in selected_subtema_tema_ids or not tema.subtemas_planificacion.exists() for tema in temas), "note": observaciones.get("tema", "")},
            {"label": "Competencias", "done": bool(competencias), "note": observaciones.get("competencias", "")},
            {"label": "Estrategias", "done": bool(estrategias), "note": observaciones.get("estrategias", "")},
            {"label": "Recursos", "done": bool(recursos), "note": observaciones.get("recursos", "")},
        ]
        completed_steps = sum(1 for step in steps if step["done"])
        action_labels = {
            "pendiente": "Ver pendiente",
            "revision": "Revisar",
            "rechazada": "Ver observacion",
            "aprobada": "Ver aprobada",
        }
        return {
            "clase": clase,
            "horario": horario,
            "estado": clase.estado_planificacion,
            "estado_label": clase.get_estado_planificacion_display(),
            "grupo": clase.materia_curso.grupo,
            "materia": clase.materia_curso.materia,
            "aula": clase.horario_aula_curso.aula_curso.aula,
            "docentes": docentes,
            "tema": clase.tema,
            "temas": temas,
            "temas_label": clase.get_temas_label(),
            "subtema": clase.subtema,
            "subtemas": subtemas,
            "topic_progress": topic_progress,
            "materia_progress": materia_progress,
            "steps": steps,
            "progress": round((completed_steps / len(steps)) * 100),
            "is_late": self.is_late(clase),
            "is_unsent": clase.estado_planificacion == "pendiente",
            "revision_note": clase.notas_revision if clase.estado_planificacion == "rechazada" else "",
            "action_label": action_labels.get(clase.estado_planificacion, "Abrir"),
            "url": reverse_lazy("academico:coordinacion_revision_planificacion_detalle", kwargs={"pk": clase.pk}),
        }

    def build_docente_history(self, clases, selected_docente):
        if not selected_docente:
            return None
        materia_cursos = {}
        for clase in clases:
            materia_cursos[clase.materia_curso_id] = clase.materia_curso
        rows = []
        for materia_curso in sorted(
            materia_cursos.values(),
            key=lambda item: (item.grupo.nombre, item.materia.nombre),
        ):
            clases_materia = [clase for clase in clases if clase.materia_curso_id == materia_curso.pk]
            state_counts = {
                "pendiente": 0,
                "revision": 0,
                "rechazada": 0,
                "aprobada": 0,
            }
            topic_ids = set()
            for clase in clases_materia:
                if clase.estado_planificacion in state_counts:
                    state_counts[clase.estado_planificacion] += 1
                topic_ids.update(tema.pk for tema in clase.get_temas_planificados())
            progress = materia_temario_progress(materia_curso, selected_docente)
            rows.append(
                {
                    "materia_curso": materia_curso,
                    "progress": progress,
                    "state_counts": state_counts,
                    "class_count": len(clases_materia),
                    "topic_count": len(topic_ids),
                }
            )
        total_subtemas = sum(row["progress"]["total"] for row in rows)
        covered_subtemas = sum(row["progress"]["covered"] for row in rows)
        return {
            "docente": selected_docente,
            "rows": rows,
            "class_count": len(clases),
            "topic_count": len({tema.pk for clase in clases for tema in clase.get_temas_planificados()}),
            "progress": {
                "covered": covered_subtemas,
                "total": total_subtemas,
                "progress": planning_percent(covered_subtemas, total_subtemas),
            },
        }


class CoordinacionInformeDocenteView(CoordinacionRequiredMixin, View):
    permission_required = "academico.view_informe_mensual_docente_clase"
    template_name = "academico/coordinacion_informe_docente.html"
    month_names = (
        "enero", "febrero", "marzo", "abril", "mayo", "junio",
        "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre",
    )

    def get(self, request):
        from .teacher_monthly_report import build_monthly_teacher_report, report_teachers

        today = timezone.localdate()
        start, end, month_value = self.get_month(request.GET.get("mes"), today)
        cutoff = min(end, today)
        teachers = report_teachers()
        selected_teacher = self.get_selected_teacher(teachers, request.GET.get("docente"))
        report = build_monthly_teacher_report(start, end, cutoff, selected_teacher)
        month_label = f"{self.month_names[start.month - 1].capitalize()} {start.year}"
        institution = Empresa.objects.filter(activa=True).order_by("pk").first() or Empresa.objects.order_by("pk").first()

        export = request.GET.get("export")
        if export in {"excel", "pdf"}:
            from .teacher_report_exports import export_teacher_report_excel, export_teacher_report_pdf

            if export == "excel":
                return export_teacher_report_excel(
                    report,
                    institution.nombre_display() if institution else "Instituto",
                    month_label,
                )
            return export_teacher_report_pdf(report, institution, month_label)

        return render(request, self.template_name, {
            "title": "Informe mensual docente",
            "report": report,
            "month_value": month_value,
            "month_label": month_label,
            "month_options": self.get_month_options(start, today),
            "teachers": teachers,
            "selected_teacher": selected_teacher,
            "selected_teacher_id": str(selected_teacher.pk) if selected_teacher else "",
            "excel_url": self.export_url(month_value, selected_teacher, "excel"),
            "pdf_url": self.export_url(month_value, selected_teacher, "pdf"),
        })

    @staticmethod
    def get_month(value, today):
        try:
            year, month = (int(part) for part in str(value or "").split("-", 1))
            if not 1 <= month <= 12:
                raise ValueError
            start = date(year, month, 1)
        except (TypeError, ValueError):
            start = today.replace(day=1)
        end = date(start.year, start.month, calendar_module.monthrange(start.year, start.month)[1])
        return start, end, f"{start:%Y-%m}"

    def get_month_options(self, selected_month, today):
        limits = Clase.objects.aggregate(first=Min("fecha"), last=Max("fecha"))
        first_date = limits["first"] or today
        last_date = limits["last"] or today
        first_month = date(first_date.year, first_date.month, 1)
        last_month = date(last_date.year, last_date.month, 1)
        current_month = date(today.year, today.month, 1)
        first_month = min(first_month, selected_month)
        last_month = max(last_month, current_month, selected_month)
        options = []
        cursor = last_month
        while cursor >= first_month:
            options.append({
                "value": f"{cursor:%Y-%m}",
                "label": f"{self.month_names[cursor.month - 1].capitalize()} {cursor.year}",
            })
            cursor = date(cursor.year - 1, 12, 1) if cursor.month == 1 else date(cursor.year, cursor.month - 1, 1)
        return options

    @staticmethod
    def get_selected_teacher(teachers, value):
        if not value:
            return None
        try:
            return teachers.filter(pk=int(value)).first()
        except (TypeError, ValueError):
            return None

    @staticmethod
    def export_url(month_value, teacher, export):
        params = {"mes": month_value, "export": export}
        if teacher:
            params["docente"] = teacher.pk
        return f"{reverse_lazy('academico:coordinacion_informe_docente')}?{urlencode(params)}"


class CoordinacionRevisionPlanificacionDetalleView(CoordinacionRequiredMixin, View):
    permission_required = "academico.review_planificacionclase"
    template_name = "academico/coordinacion_revision_planificacion_detalle.html"

    def get_clase(self):
        return get_object_or_404(
            Clase.objects.select_related(
                "materia_curso__materia",
                "materia_curso__grupo",
                "docente",
                "tema",
                "subtema",
                "horario_aula_curso__aula_curso__aula",
                "horario_aula_curso__horario_dia__horario",
            ).prefetch_related(
                "competencias",
                "estrategias",
                "recursos",
                "clase_temas__tema",
                "clase_subtemas__subtema",
                "clase_estrategias_orden__estrategia",
                Prefetch("clase_recursos", queryset=ClaseRecurso.objects.select_related("recurso")),
                "materia_curso__profesor_materia_cursos__partner",
            ),
            pk=self.kwargs["pk"],
        )

    def get(self, request, pk):
        return render(request, self.template_name, self.get_context(self.get_clase()))

    def post(self, request, pk):
        clase = self.get_clase()
        action = request.POST.get("review_action")
        notas = request.POST.get("notas_revision", "").strip()
        if action == "rechazar" and not notas:
            messages.error(request, "Escribe observaciones para rechazar la planificacion.")
            return render(request, self.template_name, self.get_context(clase))
        if action not in {"aprobar", "rechazar"}:
            messages.error(request, "Accion no valida.")
            return render(request, self.template_name, self.get_context(clase))
        if action == "aprobar" and not clase_tiene_docente(clase):
            messages.error(request, "Asigna un docente a la materia del grupo antes de aprobar la planificacion.")
            return render(request, self.template_name, self.get_context(clase))
        clase.revision_tema_ok = request.POST.get("revision_tema_ok") == "on"
        clase.revision_detalle_ok = request.POST.get("revision_detalle_ok") == "on"
        clase.revision_competencias_ok = request.POST.get("revision_competencias_ok") == "on"
        clase.revision_estrategias_ok = request.POST.get("revision_estrategias_ok") == "on"
        clase.revision_recursos_ok = request.POST.get("revision_recursos_ok") == "on"
        section_comments = self.get_section_comments(request)
        unchecked_sections = [
            label
            for key, label in self.review_sections()
            if not getattr(clase, f"revision_{key}_ok")
        ]
        if action == "aprobar" and unchecked_sections:
            messages.error(request, "Marca todos los puntos como correctos antes de aprobar.")
            return render(request, self.template_name, self.get_context(clase))
        if action == "rechazar":
            if not unchecked_sections:
                messages.error(request, "Para devolver la planificacion, deja al menos un punto observado.")
                return render(request, self.template_name, self.get_context(clase))
            missing = [
                label
                for key, label in self.review_sections()
                if not getattr(clase, f"revision_{key}_ok") and not section_comments.get(key)
            ]
            if missing:
                messages.error(request, "Agrega comentario en: " + ", ".join(missing))
                return render(request, self.template_name, self.get_context(clase))
        clase.estado_planificacion = "aprobada" if action == "aprobar" else "rechazada"
        clase.notas_revision = notas
        clase.observaciones_revision = {} if action == "aprobar" else section_comments
        clase.revisado_por = getattr(request.user, "partner", None)
        clase.fecha_revision = timezone.now()
        clase.save(update_fields=[
            "estado_planificacion",
            "notas_revision",
            "observaciones_revision",
            "revisado_por",
            "fecha_revision",
            "revision_tema_ok",
            "revision_detalle_ok",
            "revision_competencias_ok",
            "revision_estrategias_ok",
            "revision_recursos_ok",
        ])
        messages.success(request, "Revision registrada correctamente.")
        return redirect("academico:coordinacion_revision_planificaciones")

    def review_sections(self):
        return (
            ("tema", "Tema y subtemas"),
            ("competencias", "Competencias"),
            ("estrategias", "Estrategias"),
            ("recursos", "Recursos"),
        )

    def get_section_comments(self, request):
        comments = {}
        for key, _ in self.review_sections():
            if request.POST.get(f"revision_{key}_ok") == "on":
                continue
            value = request.POST.get(f"observacion_{key}", "").strip()
            if value:
                comments[key] = value
        return comments

    def get_context(self, clase):
        horario = clase.horario_aula_curso.horario_dia.horario
        docentes = get_clase_docentes(clase)
        metric_docente = docentes[0] if len(docentes) == 1 else None
        subtemas = clase.get_subtemas_planificados()
        temas = clase.get_temas_planificados()
        estrategias = clase.get_estrategias_planificadas()
        selected_subtema_tema_ids = {subtema.tema_id for subtema in subtemas}
        observaciones = clase.observaciones_revision or {}
        review_items = [
            {
                "key": key,
                "label": label,
                "ok": getattr(clase, f"revision_{key}_ok"),
                "comment": observaciones.get(key, ""),
            }
            for key, label in self.review_sections()
        ]
        planning_items = [
            {"label": "Tema", "done": bool(temas) and all(tema.pk in selected_subtema_tema_ids or not tema.subtemas_planificacion.exists() for tema in temas)},
            {"label": "Competencias", "done": clase.competencias.exists()},
            {"label": "Estrategias", "done": clase.estrategias.exists()},
            {"label": "Recursos", "done": clase.recursos.exists()},
        ]
        completed_planning_items = sum(1 for item in planning_items if item["done"])
        checked_review_items = sum(1 for item in review_items if item["ok"])
        return {
            "title": "Revisar planificacion",
            "clase": clase,
            "horario": horario,
            "docentes": docentes,
            "subtemas": subtemas,
            "temas": temas,
            "estrategias": estrategias,
            "tiene_docente": bool(docentes),
            "resource_items": self.get_resource_items(clase),
            "review_items": review_items,
            "review_total": len(review_items),
            "review_checked": checked_review_items,
            "review_progress": round((checked_review_items / len(review_items)) * 100) if review_items else 0,
            "planning_items": planning_items,
            "planning_progress": round((completed_planning_items / len(planning_items)) * 100) if planning_items else 0,
            "topic_progress": topic_temario_progress(clase.materia_curso, clase.tema, metric_docente),
            "materia_progress": materia_temario_progress(clase.materia_curso, metric_docente),
            "is_late": clase.fecha < timezone.localdate() and clase.estado_planificacion in {"pendiente", "rechazada"},
            "is_unsent": clase.estado_planificacion == "pendiente",
            "observaciones_revision": observaciones,
            "list_url": reverse_lazy("academico:coordinacion_revision_planificaciones"),
            "planificacion_docente_url": reverse_lazy("academico:planificacion_docente"),
        }

    def get_resource_items(self, clase):
        return [
            {
                "clase_recurso": item,
                "recurso": item.recurso,
                "archivo": item.archivo,
                "file_meta": file_attachment_meta(item.archivo),
            }
            for item in clase.clase_recursos.all()
        ]


class AsignaturaListView(InstitutoListView):
    model = Asignatura
    title = "Asignaturas"
    create_url_name = "academico:asignatura_nueva"
    columns = (("Codigo", "codigo"), ("Nombre", "nombre"), ("Activo", "activo"))


class AsignaturaCreateView(InstitutoCreateView):
    model = Asignatura
    form_class = AsignaturaForm
    title = "Nueva asignatura"
    success_url = reverse_lazy("academico:asignatura_list")
    cancel_url = reverse_lazy("academico:asignatura_list")


class AsignaturaUpdateView(InstitutoUpdateView):
    model = Asignatura
    form_class = AsignaturaForm
    title = "Editar asignatura"
    success_url = reverse_lazy("academico:asignatura_list")
    cancel_url = reverse_lazy("academico:asignatura_list")


class TemarioListView(InstitutoListView):
    model = Temario
    title = "Temarios"
    create_url_name = "academico:temario_nuevo"
    columns = (("Asignatura", "asignatura"), ("Nombre", "nombre"), ("Periodo", "periodo_academico"), ("Estado", "estado"))

    def get_queryset(self):
        return super().get_queryset().select_related("asignatura", "periodo_academico", "empresa")


class TemarioCreateView(InstitutoCreateView):
    model = Temario
    form_class = TemarioForm
    title = "Nuevo temario"
    success_url = reverse_lazy("academico:temario_list")
    cancel_url = reverse_lazy("academico:temario_list")


class TemarioUpdateView(InstitutoUpdateView):
    model = Temario
    form_class = TemarioForm
    title = "Editar temario"
    success_url = reverse_lazy("academico:temario_list")
    cancel_url = reverse_lazy("academico:temario_list")


class HorarioGeneralView(LoginRequiredMixin, PermissionRequiredMixin, View):
    permission_required = "academico.view_general_clase"
    template_name = "academico/horario_general.html"
    weekday_options = (
        (0, "Lunes"),
        (1, "Martes"),
        (2, "Miercoles"),
        (3, "Jueves"),
        (4, "Viernes"),
        (5, "Sabado"),
        (6, "Domingo"),
    )

    def parse_date(self, value, default=None):
        try:
            return date.fromisoformat(value) if value else default
        except (TypeError, ValueError):
            return default

    def parse_id(self, value):
        return int(value) if str(value or "").isdigit() else None

    def build_url(self, request, **changes):
        params = request.GET.copy()
        params.pop("export", None)
        for key, value in changes.items():
            if value in (None, ""):
                params.pop(key, None)
            else:
                params[key] = value
        encoded = params.urlencode()
        return f"?{encoded}" if encoded else "?"

    def get_queryset(self, request):
        teacher_assignments = ProfesorMateriaCurso.objects.filter(
            auto_generada_por_clases=False,
        ).select_related("partner")
        queryset = (
            Clase.objects.select_related(
                "materia_curso__materia",
                "materia_curso__grupo",
                "docente",
                "horario_aula_curso__aula_curso__aula",
                "horario_aula_curso__horario_dia__horario",
            )
            .prefetch_related(
                Prefetch(
                    "materia_curso__profesor_materia_cursos",
                    queryset=teacher_assignments,
                    to_attr="general_schedule_assignments",
                )
            )
        )

        view_mode = request.GET.get("vista") if request.GET.get("vista") in {"fecha", "semana"} else "fecha"
        selected_date = self.parse_date(request.GET.get("fecha"), timezone.localdate())
        weekday = self.parse_id(request.GET.get("dia"))
        if weekday not in range(7):
            weekday = None

        if view_mode == "semana":
            if weekday is not None:
                django_weekday = ((weekday + 1) % 7) + 1
                queryset = queryset.filter(fecha__week_day=django_weekday)
            start_date = self.parse_date(request.GET.get("desde"))
            end_date = self.parse_date(request.GET.get("hasta"))
            if start_date and end_date and start_date > end_date:
                start_date, end_date = end_date, start_date
            if start_date:
                queryset = queryset.filter(fecha__gte=start_date)
            if end_date:
                queryset = queryset.filter(fecha__lte=end_date)
        else:
            queryset = queryset.filter(fecha=selected_date)

        group_id = self.parse_id(request.GET.get("grupo"))
        classroom_id = self.parse_id(request.GET.get("aula"))
        subject_id = self.parse_id(request.GET.get("materia"))
        teacher_id = self.parse_id(request.GET.get("docente"))
        if group_id:
            queryset = queryset.filter(materia_curso__grupo_id=group_id)
        if classroom_id:
            queryset = queryset.filter(horario_aula_curso__aula_curso__aula_id=classroom_id)
        if subject_id:
            queryset = queryset.filter(materia_curso__materia_id=subject_id)
        if teacher_id:
            queryset = queryset.filter(
                Q(docente_override=True, docente_id=teacher_id)
                | Q(
                    docente_override=False,
                    materia_curso__profesor_materia_cursos__partner_id=teacher_id,
                    materia_curso__profesor_materia_cursos__auto_generada_por_clases=False,
                )
            )
        return queryset.distinct().order_by(
            "fecha",
            "horario_aula_curso__horario_dia__horario__hora_inicio",
            "materia_curso__grupo__nombre",
            "materia_curso__materia__nombre",
        )

    def prepare_clases(self, queryset):
        clases = list(queryset)
        for clase in clases:
            horario = clase.horario_aula_curso.horario_dia.horario
            if clase.docente_override:
                docentes = [clase.docente] if clase.docente_id else []
            else:
                docentes = [
                    assignment.partner
                    for assignment in getattr(clase.materia_curso, "general_schedule_assignments", [])
                ]
            clase.horario_inicio = horario.hora_inicio
            clase.horario_fin = horario.hora_fin
            clase.aula_general = clase.horario_aula_curso.aula_curso.aula
            clase.docentes_general = docentes
            clase.docentes_label = ", ".join(docente.nombre_completo() for docente in docentes) or "Sin docente"
        return clases

    def export_csv(self, clases, view_mode, selected_date, weekday):
        if view_mode == "fecha":
            suffix = selected_date.isoformat()
        elif weekday is None:
            suffix = "todos_los_dias"
        else:
            suffix = self.weekday_options[weekday][1].lower()
        response = HttpResponse(content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="horario_general_{suffix}.csv"'
        response.write("\ufeff")
        writer = csv.writer(response)
        writer.writerow(["Fecha", "Dia", "Hora inicio", "Hora fin", "Materia", "Grupo", "Aula", "Docente", "Estado"])
        for clase in clases:
            writer.writerow(
                [
                    clase.fecha.strftime("%d/%m/%Y"),
                    self.weekday_options[clase.fecha.weekday()][1],
                    clase.horario_inicio.strftime("%H:%M"),
                    clase.horario_fin.strftime("%H:%M"),
                    clase.materia_curso.materia.nombre,
                    clase.materia_curso.grupo.nombre,
                    str(clase.aula_general),
                    clase.docentes_label,
                    clase.get_estado_planificacion_display(),
                ]
            )
        return response

    def get(self, request):
        view_mode = request.GET.get("vista") if request.GET.get("vista") in {"fecha", "semana"} else "fecha"
        selected_date = self.parse_date(request.GET.get("fecha"), timezone.localdate())
        weekday = self.parse_id(request.GET.get("dia"))
        if weekday not in range(7):
            weekday = None
        clases = self.prepare_clases(self.get_queryset(request))

        if request.GET.get("export") == "csv":
            return self.export_csv(clases, view_mode, selected_date, weekday)

        grouped_clases = []
        for clase in clases:
            if not grouped_clases or grouped_clases[-1]["date"] != clase.fecha:
                grouped_clases.append(
                    {
                        "date": clase.fecha,
                        "label": f"{self.weekday_options[clase.fecha.weekday()][1]} {clase.fecha:%d/%m/%Y}",
                        "clases": [],
                    }
                )
            grouped_clases[-1]["clases"].append(clase)

        group_ids = {clase.materia_curso.grupo_id for clase in clases}
        classroom_ids = {clase.aula_general.pk for clase in clases}
        teacher_ids = {docente.pk for clase in clases for docente in clase.docentes_general}
        export_url = self.build_url(request, export="csv")
        return render(
            request,
            self.template_name,
            {
                "title": "Horario general",
                "view_mode": view_mode,
                "selected_date": selected_date,
                "selected_weekday": weekday,
                "weekday_options": self.weekday_options,
                "grouped_clases": grouped_clases,
                "total_clases": len(clases),
                "total_grupos": len(group_ids),
                "total_aulas": len(classroom_ids),
                "total_docentes": len(teacher_ids),
                "grupos": Curso.objects.filter(materia_cursos__clases__isnull=False).distinct().order_by("nombre"),
                "aulas": Aula.objects.filter(aula_cursos__horario_aula_cursos__clases__isnull=False).distinct().order_by("nombre"),
                "materias": Materia.objects.filter(materia_cursos__clases__isnull=False).distinct().order_by("nombre"),
                "docentes": Partner.objects.filter(es_docente=True, activo=True).order_by("nombre", "apellido"),
                "selected_group": request.GET.get("grupo", ""),
                "selected_classroom": request.GET.get("aula", ""),
                "selected_subject": request.GET.get("materia", ""),
                "selected_teacher": request.GET.get("docente", ""),
                "date_view_url": self.build_url(request, vista="fecha", fecha=selected_date.isoformat(), dia=None, desde=None, hasta=None),
                "weekday_view_url": self.build_url(request, vista="semana", dia=weekday, fecha=None),
                "previous_day_url": self.build_url(request, vista="fecha", fecha=(selected_date - timedelta(days=1)).isoformat()),
                "next_day_url": self.build_url(request, vista="fecha", fecha=(selected_date + timedelta(days=1)).isoformat()),
                "today_url": self.build_url(request, vista="fecha", fecha=timezone.localdate().isoformat()),
                "export_url": export_url,
            },
        )


class HorarioClaseListView(InstitutoListView):
    model = HorarioClase
    title = "Horarios de clase"
    create_url_name = "academico:horario_asignacion"
    update_url_name = "academico:horario_editar"
    columns = (
        ("Fecha", "fecha"),
        ("Hora", "rango_hora"),
        ("Aula", "aula"),
        ("Asignatura", "asignatura"),
        ("Docente", "docente"),
        ("Tutor", "tutor"),
        ("Periodo", "periodo_academico"),
        ("Estado", "estado"),
    )

    def get_queryset(self):
        queryset = (
            super()
            .get_queryset()
            .select_related("empresa", "periodo_academico", "aula", "asignatura", "docente", "tutor")
        )
        user = self.request.user
        if not can_view_all_horarios(user):
            queryset = queryset.filter(docente__usuario=user)
        q = self.request.GET.get("q")
        if q:
            queryset = queryset.filter(
                Q(aula__nombre__icontains=q)
                | Q(asignatura__nombre__icontains=q)
                | Q(docente__nombre__icontains=q)
                | Q(tutor__nombre__icontains=q)
                | Q(periodo_academico__nombre__icontains=q)
            )
        return queryset

    def get_column_value(self, obj, attr):
        if attr == "rango_hora":
            return f"{obj.hora_inicio:%H:%M} - {obj.hora_fin:%H:%M}"
        return super().get_column_value(obj, attr)


class HorarioClaseCreateView(InstitutoCreateView):
    model = HorarioClase
    form_class = HorarioClaseForm
    title = "Nuevo horario de clase"
    success_url = reverse_lazy("academico:horario_list")
    cancel_url = reverse_lazy("academico:horario_list")


class HorarioClaseUpdateView(InstitutoUpdateView):
    model = HorarioClase
    form_class = HorarioClaseForm
    title = "Editar horario de clase"
    success_url = reverse_lazy("academico:horario_list")
    cancel_url = reverse_lazy("academico:horario_list")


class HorarioAsignacionView(LoginRequiredMixin, PermissionRequiredMixin, View):
    permission_required = "academico.add_horarioclase"
    template_name = "academico/horario_asignacion.html"

    def get_empresa(self):
        return Empresa.objects.filter(activa=True).first() or Empresa.objects.first()

    def get(self, request):
        empresa = self.get_empresa()
        initial = {}
        if empresa:
            periodo = empresa.periodoacademico_set.filter(activo=True).order_by("-fecha_inicio", "nombre").first()
            initial["periodo_academico"] = getattr(periodo, "pk", None)
            if periodo and periodo.fecha_inicio:
                initial["fecha_inicio"] = periodo.fecha_inicio.isoformat()
            if periodo and periodo.fecha_fin:
                initial["fecha_fin"] = periodo.fecha_fin.isoformat()
            initial["aula"] = getattr(empresa.aula_set.filter(activo=True).first(), "pk", None)
        selected_date = request.GET.get("date")
        if selected_date:
            try:
                parsed_date = date.fromisoformat(selected_date)
                initial["fecha_inicio"] = parsed_date.isoformat()
                initial["fecha_fin"] = parsed_date.isoformat()
                initial["dias_semana"] = [str(parsed_date.weekday())]
            except ValueError:
                pass
        if request.GET.get("aula"):
            initial["aula"] = request.GET.get("aula")
        if request.GET.get("periodo"):
            initial["periodo_academico"] = request.GET.get("periodo")
        base_form = HorarioAsignacionBaseForm(empresa=empresa, initial=initial)
        formset = HorarioAsignacionFormSet(form_kwargs={"empresa": empresa})
        return render(request, self.template_name, self.get_context(base_form, formset))

    def post(self, request):
        empresa = self.get_empresa()
        base_form = HorarioAsignacionBaseForm(request.POST, empresa=empresa)
        formset = HorarioAsignacionFormSet(request.POST, form_kwargs={"empresa": empresa})
        saved = 0
        skipped = 0
        if base_form.is_valid():
            periodo = base_form.cleaned_data["periodo_academico"]
            aula = base_form.cleaned_data["aula"]
            current_date = base_form.cleaned_data["fecha_inicio"]
            end_date = base_form.cleaned_data["fecha_fin"]
            weekdays = {int(day) for day in base_form.cleaned_data["dias_semana"]}
            while current_date <= end_date:
                if current_date.weekday() not in weekdays:
                    current_date += timedelta(days=1)
                    continue
                horario = HorarioClase(
                    empresa=empresa,
                    periodo_academico=periodo,
                    aula=aula,
                    fecha=current_date,
                    hora_inicio=base_form.cleaned_data["hora_inicio"],
                    hora_fin=base_form.cleaned_data["hora_fin"],
                    asignatura=base_form.cleaned_data["asignatura"],
                    docente=base_form.cleaned_data["docente"],
                    tutor=base_form.cleaned_data.get("tutor"),
                    estado="programada",
                    activo=True,
                    usuario_updated=request.user,
                )
                try:
                    horario.full_clean()
                    horario.save()
                    PlanificacionClase.objects.get_or_create(
                        horario_clase=horario,
                        defaults={
                            "empresa": empresa,
                            "docente": horario.docente,
                            "aula": horario.aula,
                            "asignatura": horario.asignatura,
                            "fecha_planificada": horario.fecha,
                            "objetivo": "",
                            "estado": "pendiente",
                            "activo": True,
                            "usuario_updated": request.user,
                        },
                    )
                    saved += 1
                except ValidationError:
                    skipped += 1
                current_date += timedelta(days=1)
            if saved:
                message = f"{saved} clase(s) programada(s)."
                if skipped:
                    message += f" {skipped} no se crearon por cruces de aula o docente."
                messages.success(request, message)
                return redirect("academico:horario_calendario")
            if skipped:
                base_form.add_error(None, "No se crearon horarios porque todos cruzan con otra clase del aula o docente.")
        return render(request, self.template_name, self.get_context(base_form, formset))

    def get_context(self, base_form, formset):
        return {
            "title": "Asignar horarios",
            "base_form": base_form,
            "formset": formset,
            "calendar_url": reverse_lazy("academico:horario_calendario"),
            "cancel_url": reverse_lazy("academico:horario_list"),
        }


class HorarioCalendarioView(LoginRequiredMixin, PermissionRequiredMixin, View):
    permission_required = "academico.view_horarioclase"
    template_name = "academico/horario_calendario.html"
    month_names = (
        "",
        "Enero",
        "Febrero",
        "Marzo",
        "Abril",
        "Mayo",
        "Junio",
        "Julio",
        "Agosto",
        "Septiembre",
        "Octubre",
        "Noviembre",
        "Diciembre",
    )

    def get_month_date(self, request, queryset):
        today = timezone.localdate()
        first_horario = queryset.order_by("fecha", "hora_inicio").first()
        default_date = first_horario.fecha if first_horario else today
        try:
            year = int(request.GET.get("year") or default_date.year)
            month = int(request.GET.get("month") or default_date.month)
            return date(year, month, 1)
        except (TypeError, ValueError):
            return date(default_date.year, default_date.month, 1)

    def get_focus_date(self, request, queryset):
        month_date = self.get_month_date(request, queryset)
        try:
            return date.fromisoformat(request.GET.get("date") or month_date.isoformat())
        except ValueError:
            return month_date

    def build_calendar_url(self, target_date, filters, view_mode="month"):
        params = {"view": view_mode, "date": target_date.isoformat(), "year": target_date.year, "month": target_date.month}
        params.update({key: value for key, value in filters.items() if value})
        return f"?{urlencode(params)}"

    def can_view_all(self, user):
        return can_view_all_horarios(user)

    def get(self, request):
        can_add_horario = request.user.has_perm("academico.add_horarioclase")
        can_change_horario = request.user.has_perm("academico.change_horarioclase")
        queryset = (
            HorarioClase.objects.select_related("periodo_academico", "aula", "asignatura", "docente", "tutor")
            .filter(activo=True)
            .order_by("fecha", "hora_inicio", "aula__nombre")
        )
        can_view_all = self.can_view_all(request.user)
        if not can_view_all:
            queryset = queryset.filter(docente__usuario=request.user)
        options_queryset = queryset
        periodo_id = request.GET.get("periodo")
        aula_id = request.GET.get("aula")
        if periodo_id:
            queryset = queryset.filter(periodo_academico_id=periodo_id)
        if aula_id:
            queryset = queryset.filter(aula_id=aula_id)
        sidebar_horarios = list(queryset)
        for index, horario in enumerate(sidebar_horarios):
            horario.color_index = (index % 5) + 1

        view_mode = request.GET.get("view") if request.GET.get("view") in {"day", "week", "month"} else "month"
        focus_date = self.get_focus_date(request, queryset)
        month_date = focus_date.replace(day=1)
        next_month = (month_date.replace(day=28) + timedelta(days=4)).replace(day=1)
        previous_month = (month_date - timedelta(days=1)).replace(day=1)
        month_end = next_month - timedelta(days=1)
        month_horarios = list(queryset.filter(fecha__range=(month_date, month_end)))

        horarios_by_date = {}
        for index, horario in enumerate(month_horarios):
            horario.color_index = (index % 5) + 1
            horarios_by_date.setdefault(horario.fecha, []).append(horario)

        calendar_weeks = []
        month_calendar = calendar_module.Calendar(firstweekday=0)
        for week in month_calendar.monthdatescalendar(month_date.year, month_date.month):
            calendar_weeks.append(
                [
                    {
                        "date": day,
                        "in_month": day.month == month_date.month,
                        "is_today": day == timezone.localdate(),
                        "is_selected": day == focus_date,
                        "url": self.build_calendar_url(day, {"periodo": periodo_id or "", "aula": aula_id or ""}, view_mode),
                        "horarios": horarios_by_date.get(day, []),
                    }
                    for day in week
                ]
            )

        today_month = timezone.localdate().replace(day=1)
        filters = {"periodo": periodo_id or "", "aula": aula_id or ""}
        week_start = focus_date - timedelta(days=focus_date.weekday())
        week_days = []
        for offset in range(7):
            day = week_start + timedelta(days=offset)
            week_horarios = list(queryset.filter(fecha=day))
            for index, horario in enumerate(week_horarios):
                horario.color_index = (index % 5) + 1
            week_days.append(
                {
                    "date": day,
                    "is_today": day == timezone.localdate(),
                    "is_selected": day == focus_date,
                    "url": self.build_calendar_url(day, filters, "week"),
                    "horarios": week_horarios,
                }
            )
        day_horarios = list(queryset.filter(fecha=focus_date))
        for index, horario in enumerate(day_horarios):
            horario.color_index = (index % 5) + 1
        selected_date_label = f"{focus_date.day} {self.month_names[focus_date.month]} {focus_date.year}"
        assign_selected_url = reverse_lazy("academico:horario_asignacion")
        assign_params = {"date": focus_date.isoformat(), "periodo": periodo_id or "", "aula": aula_id or ""}
        assign_selected_url = f"{assign_selected_url}?{urlencode({k: v for k, v in assign_params.items() if v})}"
        if view_mode == "day":
            previous_url = self.build_calendar_url(focus_date - timedelta(days=1), filters, view_mode)
            next_url = self.build_calendar_url(focus_date + timedelta(days=1), filters, view_mode)
        elif view_mode == "week":
            previous_url = self.build_calendar_url(focus_date - timedelta(days=7), filters, view_mode)
            next_url = self.build_calendar_url(focus_date + timedelta(days=7), filters, view_mode)
        else:
            previous_url = self.build_calendar_url(previous_month, filters, view_mode)
            next_url = self.build_calendar_url(next_month, filters, view_mode)
        event_classes = ("important", "success", "info", "chill", "")
        calendar_events = []
        for index, horario in enumerate(queryset):
            calendar_events.append(
                {
                    "id": horario.pk,
                    "title": f"{horario.asignatura} · {horario.aula}",
                    "start": f"{horario.fecha.isoformat()}T{horario.hora_inicio.strftime('%H:%M:%S')}",
                    "end": f"{horario.fecha.isoformat()}T{horario.hora_fin.strftime('%H:%M:%S')}",
                    "allDay": False,
                    "className": event_classes[index % len(event_classes)],
                    "url": str(reverse_lazy("academico:horario_editar", kwargs={"pk": horario.pk})) if can_change_horario else "",
                    "description": f"{horario.hora_inicio:%H:%M} - {horario.hora_fin:%H:%M} · {horario.asignatura} · {horario.aula} · {horario.docente}",
                }
            )

        return render(
            request,
            self.template_name,
            {
                "title": "Calendario de horarios",
                "view_mode": view_mode,
                "month_label": f"{self.month_names[month_date.month]} {month_date.year}",
                "selected_date_label": selected_date_label,
                "selected_date_iso": focus_date.isoformat(),
                "calendar_weeks": calendar_weeks,
                "week_days": week_days,
                "day_horarios": day_horarios,
                "month_horarios": month_horarios[:14],
                "calendar_sidebar_horarios": sidebar_horarios,
                "periodos": options_queryset.values_list("periodo_academico_id", "periodo_academico__nombre")
                .distinct()
                .order_by("periodo_academico__nombre"),
                "aulas": options_queryset.values_list("aula_id", "aula__nombre").distinct().order_by("aula__nombre"),
                "selected_periodo": periodo_id or "",
                "selected_aula": aula_id or "",
                "can_view_all_horarios": can_view_all,
                "can_add_horario": can_add_horario,
                "can_change_horario": can_change_horario,
                "day_view_url": self.build_calendar_url(focus_date, filters, "day"),
                "week_view_url": self.build_calendar_url(focus_date, filters, "week"),
                "month_view_url": self.build_calendar_url(focus_date, filters, "month"),
                "previous_month_url": previous_url,
                "next_month_url": next_url,
                "today_url": self.build_calendar_url(today_month, filters, view_mode),
                "assign_selected_url": assign_selected_url,
                "calendar_events_json": json.dumps(calendar_events),
                "calendar_default_view": {"day": "agendaDay", "week": "agendaWeek", "month": "month"}[view_mode],
                "calendar_default_date": focus_date.isoformat(),
                "current_year": month_date.year,
                "current_month": month_date.month,
            },
        )


class TemaAsignadoCrudMixin(TemasAsignadosMixin):
    def get_queryset(self):
        queryset = super().get_queryset()
        if self.temas_restringidos():
            queryset = queryset.filter(planificacion__materia_curso__in=self.get_materias_curso_permitidas())
        return queryset

    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        if self.temas_restringidos():
            form.fields["planificacion"].queryset = PlanificacionDocente.objects.filter(
                materia_curso__in=self.get_materias_curso_permitidas()
            )
        return form


class TemaListView(TemaAsignadoCrudMixin, InstitutoListView):
    model = Tema
    title = "Temas"
    create_url_name = "academico:tema_nuevo"
    columns = (("Planificacion", "planificacion"), ("Orden", "orden"), ("Nombre", "nombre"), ("Detalle", "detalle"))

    def get_queryset(self):
        return super().get_queryset().select_related("planificacion", "planificacion__materia_curso")


class TemaCreateView(TemaAsignadoCrudMixin, InstitutoCreateView):
    model = Tema
    form_class = TemaForm
    title = "Nuevo tema"
    success_url = reverse_lazy("academico:tema_list")
    cancel_url = reverse_lazy("academico:tema_list")


class TemaUpdateView(TemaAsignadoCrudMixin, InstitutoUpdateView):
    model = Tema
    form_class = TemaForm
    title = "Editar tema"
    success_url = reverse_lazy("academico:tema_list")
    cancel_url = reverse_lazy("academico:tema_list")


class PlanificacionClaseListView(InstitutoListView):
    model = PlanificacionClase
    template_name = "academico/planificacion_list.html"
    title = "Planificacion de clases"
    update_url_name = "academico:planificacion_editar"
    columns = (
        ("Fecha", "fecha_planificada"),
        ("Docente", "docente"),
        ("Aula", "aula"),
        ("Asignatura", "asignatura"),
        ("Tema", "tema"),
        ("Estado", "estado"),
    )

    def get_queryset(self):
        queryset = super().get_queryset().select_related("docente", "aula", "asignatura", "tema", "empresa", "horario_clase")
        user = self.request.user
        if not user.is_superuser and not user.groups.filter(name="Director").exists():
            queryset = queryset.filter(docente__usuario=user)
        estado = self.request.GET.get("estado")
        if estado:
            queryset = queryset.filter(estado=estado)
        q = self.request.GET.get("q")
        if q:
            queryset = queryset.filter(
                Q(docente__nombre__icontains=q)
                | Q(aula__nombre__icontains=q)
                | Q(asignatura__nombre__icontains=q)
                | Q(tema__nombre__icontains=q)
            )
        return queryset

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["estado_choices"] = PlanificacionClase.ESTADO_CHOICES
        context["selected_estado"] = self.request.GET.get("estado", "")
        return context

    def get_action_label(self, obj):
        return "Revisar"


class PlanificacionClaseCreateView(InstitutoCreateView):
    model = PlanificacionClase
    form_class = PlanificacionClaseForm
    title = "Nueva planificacion"
    success_url = reverse_lazy("academico:planificacion_list")
    cancel_url = reverse_lazy("academico:planificacion_list")


class PlanificacionClaseUpdateView(InstitutoUpdateView):
    model = PlanificacionClase
    form_class = PlanificacionClaseForm
    title = "Editar planificacion"
    success_url = reverse_lazy("academico:planificacion_list")
    cancel_url = reverse_lazy("academico:planificacion_list")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["planificacion_resumen"] = self.object
        user = self.request.user
        can_review = (
            user.is_superuser
            or user.groups.filter(name="Director").exists()
            or user.has_perm("academico.review_planificacionclase")
        )
        context["review_enabled"] = can_review and self.object.estado == "revision"
        context["show_save_button"] = (not can_review) and self.object.estado in {"pendiente", "rechazada"}
        return context

    def get_queryset(self):
        queryset = super().get_queryset().select_related("docente")
        user = self.request.user
        if not user.is_superuser and not user.groups.filter(name="Director").exists():
            queryset = queryset.filter(docente__usuario=user)
        return queryset

    def form_valid(self, form):
        user = self.request.user
        if not user.is_superuser and not user.groups.filter(name="Director").exists():
            if form.instance.estado in {"pendiente", "rechazada"}:
                form.instance.estado = "revision"
        return super().form_valid(form)

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        review_action = request.POST.get("review_action")
        user = request.user
        can_review = (
            user.is_superuser
            or user.groups.filter(name="Director").exists()
            or user.has_perm("academico.review_planificacionclase")
        )
        if review_action and can_review:
            self.object.notas_revision = request.POST.get("notas_revision", "")
            self.object.fecha_revision = timezone.now()
            if review_action == "aprobar":
                self.object.estado = "aprobada"
                messages.success(request, "Planificacion aprobada.")
            elif review_action == "rechazar":
                if not self.object.notas_revision.strip():
                    messages.error(request, "Escribe observaciones para devolver la planificacion.")
                    return redirect(request.path)
                self.object.estado = "rechazada"
                messages.success(request, "Planificacion rechazada y devuelta para subsanar.")
            self.object.usuario_updated = request.user
            self.object.save(update_fields=["notas_revision", "fecha_revision", "estado", "usuario_updated", "updated"])
            return redirect(self.success_url)
        return super().post(request, *args, **kwargs)


class BancoPreguntaListView(InstitutoListView):
    model = BancoPregunta
    title = "Bancos de preguntas"
    create_url_name = "academico:banco_nuevo"
    columns = (("Asignatura", "asignatura"), ("Tema", "tema"), ("Tipo", "tipo"), ("Meta", "meta_preguntas"), ("Revisado", "revisado_coordinacion"))

    def get_queryset(self):
        return super().get_queryset().select_related("asignatura", "tema", "subtema", "empresa")


class BancoPreguntaCreateView(InstitutoCreateView):
    model = BancoPregunta
    form_class = BancoPreguntaForm
    title = "Nuevo banco de preguntas"
    success_url = reverse_lazy("academico:banco_list")
    cancel_url = reverse_lazy("academico:banco_list")


class BancoPreguntaUpdateView(InstitutoUpdateView):
    model = BancoPregunta
    form_class = BancoPreguntaForm
    title = "Editar banco de preguntas"
    success_url = reverse_lazy("academico:banco_list")
    cancel_url = reverse_lazy("academico:banco_list")


class PreguntaListView(InstitutoListView):
    model = Pregunta
    title = "Preguntas"
    create_url_name = "academico:pregunta_nueva"
    columns = (("Banco", "banco_pregunta"), ("Enunciado", "enunciado"), ("Dificultad", "dificultad"), ("Estado", "estado"), ("Creado por", "creado_por"))

    def get_queryset(self):
        return super().get_queryset().select_related("banco_pregunta", "creado_por")

    def get_column_value(self, obj, attr):
        value = super().get_column_value(obj, attr)
        if attr == "enunciado" and len(value) > 90:
            return f"{value[:90]}..."
        return value


class PreguntaCreateView(InstitutoCreateView):
    model = Pregunta
    form_class = PreguntaForm
    title = "Nueva pregunta"
    success_url = reverse_lazy("academico:pregunta_list")
    cancel_url = reverse_lazy("academico:pregunta_list")


class PreguntaUpdateView(InstitutoUpdateView):
    model = Pregunta
    form_class = PreguntaForm
    title = "Editar pregunta"
    success_url = reverse_lazy("academico:pregunta_list")
    cancel_url = reverse_lazy("academico:pregunta_list")
