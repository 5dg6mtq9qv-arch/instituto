import uuid
from decimal import Decimal
from html import unescape

from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

from .durations import duration_to_minutes
from .storage import BolsaRecursosStorage


class Asignatura(models.Model):
    empresa = models.ForeignKey(
        "core.Empresa",
        db_column="id_empresa",
        on_delete=models.DO_NOTHING,
    )
    codigo = models.CharField(max_length=40)
    nombre = models.CharField(max_length=160)
    activo = models.BooleanField(default=True)
    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)
    usuario_updated = models.ForeignKey(
        "auth.User",
        db_column="id_usuario_updated",
        on_delete=models.DO_NOTHING,
        blank=True,
        null=True,
        related_name="asignaturas_actualizadas",
    )

    class Meta:
        db_table = '"academico"."asignatura"'
        unique_together = (("empresa", "codigo"),)
        ordering = ["nombre"]

    def __str__(self):
        return self.nombre


class Temario(models.Model):
    ESTADO_CHOICES = (
        ("borrador", "Borrador"),
        ("activo", "Activo"),
        ("archivado", "Archivado"),
    )

    empresa = models.ForeignKey(
        "core.Empresa",
        db_column="id_empresa",
        on_delete=models.DO_NOTHING,
    )
    periodo_academico = models.ForeignKey(
        "matricula.PeriodoAcademico",
        db_column="id_periodo_academico",
        on_delete=models.DO_NOTHING,
        blank=True,
        null=True,
    )
    asignatura = models.ForeignKey(
        Asignatura,
        db_column="id_asignatura",
        on_delete=models.DO_NOTHING,
        related_name="temarios",
    )
    nombre = models.CharField(max_length=180)
    estado = models.CharField(max_length=20, choices=ESTADO_CHOICES, default="borrador")
    activo = models.BooleanField(default=True)
    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)
    usuario_updated = models.ForeignKey(
        "auth.User",
        db_column="id_usuario_updated",
        on_delete=models.DO_NOTHING,
        blank=True,
        null=True,
        related_name="temarios_actualizados",
    )

    class Meta:
        db_table = '"academico"."temario"'
        ordering = ["asignatura", "nombre"]

    def __str__(self):
        return f"{self.asignatura} - {self.nombre}"


class DocenteAsignatura(models.Model):
    empresa = models.ForeignKey(
        "core.Empresa",
        db_column="id_empresa",
        on_delete=models.DO_NOTHING,
    )
    docente = models.ForeignKey(
        "core.Partner",
        db_column="id_docente",
        on_delete=models.DO_NOTHING,
        related_name="docente_asignaturas",
    )
    asignatura = models.ForeignKey(
        Asignatura,
        db_column="id_asignatura",
        on_delete=models.DO_NOTHING,
    )
    periodo_academico = models.ForeignKey(
        "matricula.PeriodoAcademico",
        db_column="id_periodo_academico",
        on_delete=models.DO_NOTHING,
    )
    aula = models.ForeignKey(
        "matricula.Aula",
        db_column="id_aula",
        on_delete=models.DO_NOTHING,
        blank=True,
        null=True,
    )
    activo = models.BooleanField(default=True)
    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)
    usuario_updated = models.ForeignKey(
        "auth.User",
        db_column="id_usuario_updated",
        on_delete=models.DO_NOTHING,
        blank=True,
        null=True,
        related_name="docente_asignaturas_actualizadas",
    )

    class Meta:
        db_table = '"academico"."docente_asignatura"'
        ordering = ["periodo_academico", "asignatura", "docente"]

    def __str__(self):
        return f"{self.docente} - {self.asignatura}"


class HorarioClase(models.Model):
    ESTADO_CHOICES = (
        ("programada", "Programada"),
        ("realizada", "Realizada"),
        ("no_dio_clases", "No dio clases"),
        ("reprogramada", "Reprogramada"),
        ("cancelada", "Cancelada"),
    )

    empresa = models.ForeignKey(
        "core.Empresa",
        db_column="id_empresa",
        on_delete=models.DO_NOTHING,
    )
    periodo_academico = models.ForeignKey(
        "matricula.PeriodoAcademico",
        db_column="id_periodo_academico",
        on_delete=models.DO_NOTHING,
        related_name="horarios_clase",
    )
    aula = models.ForeignKey(
        "matricula.Aula",
        db_column="id_aula",
        on_delete=models.DO_NOTHING,
        related_name="horarios_clase",
    )
    asignatura = models.ForeignKey(
        Asignatura,
        db_column="id_asignatura",
        on_delete=models.DO_NOTHING,
        related_name="horarios_clase",
    )
    docente = models.ForeignKey(
        "core.Partner",
        db_column="id_docente",
        on_delete=models.DO_NOTHING,
        related_name="horarios_docente",
    )
    fecha = models.DateField()
    hora_inicio = models.TimeField()
    hora_fin = models.TimeField()
    tutor = models.ForeignKey(
        "core.Partner",
        db_column="id_tutor",
        on_delete=models.DO_NOTHING,
        blank=True,
        null=True,
        related_name="horarios_tutor",
    )
    tema_previsto = models.TextField(blank=True, null=True)
    observacion = models.TextField(blank=True, null=True)
    estado = models.CharField(max_length=20, choices=ESTADO_CHOICES, default="programada")
    activo = models.BooleanField(default=True)
    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)
    usuario_updated = models.ForeignKey(
        "auth.User",
        db_column="id_usuario_updated",
        on_delete=models.DO_NOTHING,
        blank=True,
        null=True,
        related_name="horarios_clase_actualizados",
    )

    class Meta:
        db_table = '"academico"."horario_clase"'
        ordering = ["fecha", "hora_inicio", "aula", "asignatura"]
        unique_together = (("periodo_academico", "aula", "fecha", "hora_inicio", "hora_fin"),)
        permissions = (("view_all_horarioclase", "Puede ver todos los horarios"),)

    def clean(self):
        super().clean()
        if self.hora_inicio and self.hora_fin and self.hora_inicio >= self.hora_fin:
            raise ValidationError({"hora_fin": "La hora fin debe ser mayor que la hora inicio."})

        if not self.fecha or not self.hora_inicio or not self.hora_fin:
            return

        overlapping = HorarioClase.objects.filter(
            fecha=self.fecha,
            activo=True,
            hora_inicio__lt=self.hora_fin,
            hora_fin__gt=self.hora_inicio,
        ).exclude(pk=self.pk)
        if self.aula_id and overlapping.filter(aula_id=self.aula_id).exists():
            raise ValidationError("Ya existe una clase en esa aula dentro del mismo horario.")
        if self.docente_id and overlapping.filter(docente_id=self.docente_id).exists():
            raise ValidationError("El docente ya tiene otra clase dentro del mismo horario.")

    def __str__(self):
        return f"{self.fecha} {self.hora_inicio}-{self.hora_fin} {self.aula} {self.asignatura}"


class PlanificacionClase(models.Model):
    ESTADO_CHOICES = (
        ("pendiente", "Pendiente"),
        ("revision", "En revision"),
        ("aprobada", "Aprobada"),
        ("rechazada", "Rechazada"),
        ("completada", "Completada"),
    )

    empresa = models.ForeignKey(
        "core.Empresa",
        db_column="id_empresa",
        on_delete=models.DO_NOTHING,
    )
    horario_clase = models.OneToOneField(
        HorarioClase,
        db_column="id_horario_clase",
        on_delete=models.DO_NOTHING,
        blank=True,
        null=True,
        related_name="planificacion",
    )
    docente = models.ForeignKey(
        "core.Partner",
        db_column="id_docente",
        on_delete=models.DO_NOTHING,
        related_name="planificaciones_docente",
    )
    aula = models.ForeignKey(
        "matricula.Aula",
        db_column="id_aula",
        on_delete=models.DO_NOTHING,
    )
    asignatura = models.ForeignKey(
        Asignatura,
        db_column="id_asignatura",
        on_delete=models.DO_NOTHING,
    )
    tema = models.ForeignKey(
        "academico.Tema",
        db_column="id_tema",
        on_delete=models.DO_NOTHING,
        blank=True,
        null=True,
    )
    subtema = models.ForeignKey(
        "academico.Subtema",
        db_column="id_subtema",
        on_delete=models.DO_NOTHING,
        blank=True,
        null=True,
    )
    numero_clase = models.IntegerField(default=1)
    fecha_planificada = models.DateField()
    objetivo = models.TextField(blank=True, null=True)
    competencias = models.TextField(blank=True, null=True)
    estrategias = models.TextField(blank=True, null=True)
    actividades = models.TextField(blank=True, null=True)
    recursos_previstos = models.TextField(blank=True, null=True)
    estado = models.CharField(max_length=20, choices=ESTADO_CHOICES, default="pendiente")
    revisado_por = models.ForeignKey(
        "core.Partner",
        db_column="id_revisado_por",
        on_delete=models.DO_NOTHING,
        blank=True,
        null=True,
        related_name="planificaciones_revisadas",
    )
    fecha_revision = models.DateTimeField(blank=True, null=True)
    notas_revision = models.TextField(blank=True, null=True)
    activo = models.BooleanField(default=True)
    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)
    usuario_updated = models.ForeignKey(
        "auth.User",
        db_column="id_usuario_updated",
        on_delete=models.DO_NOTHING,
        blank=True,
        null=True,
        related_name="planificaciones_actualizadas",
    )

    class Meta:
        db_table = '"academico"."planificacion_clase"'
        ordering = ["fecha_planificada", "aula", "numero_clase"]
        permissions = (("review_planificacionclase", "Puede revisar planificaciones de clase"),)

    def __str__(self):
        return f"{self.asignatura} ({self.fecha_planificada})"


class RecursoClase(models.Model):
    TIPO_CHOICES = (
        ("documento", "Documento"),
        ("video", "Video"),
        ("enlace", "Enlace"),
        ("diapositiva", "Diapositiva"),
        ("otro", "Otro"),
    )

    planificacion_clase = models.ForeignKey(
        PlanificacionClase,
        db_column="id_planificacion_clase",
        on_delete=models.DO_NOTHING,
        related_name="recursos",
    )
    titulo = models.CharField(max_length=180)
    tipo = models.CharField(max_length=20, choices=TIPO_CHOICES, default="documento")
    url = models.TextField(blank=True, null=True)
    archivo = models.FileField(upload_to="academico/recursos/", blank=True, null=True)
    listo = models.BooleanField(default=False)
    creado_por = models.ForeignKey(
        "core.Partner",
        db_column="id_creado_por",
        on_delete=models.DO_NOTHING,
        blank=True,
        null=True,
    )
    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)
    usuario_updated = models.ForeignKey(
        "auth.User",
        db_column="id_usuario_updated",
        on_delete=models.DO_NOTHING,
        blank=True,
        null=True,
        related_name="recursos_clase_actualizados",
    )

    class Meta:
        db_table = '"academico"."recurso_clase"'
        ordering = ["titulo"]

    def __str__(self):
        return self.titulo


class BancoPregunta(models.Model):
    TIPO_CHOICES = (
        ("proceso", "Proceso"),
        ("final", "Simulador/final"),
    )

    empresa = models.ForeignKey(
        "core.Empresa",
        db_column="id_empresa",
        on_delete=models.DO_NOTHING,
    )
    asignatura = models.ForeignKey(
        Asignatura,
        db_column="id_asignatura",
        on_delete=models.DO_NOTHING,
    )
    tema = models.ForeignKey(
        "academico.Tema",
        db_column="id_tema",
        on_delete=models.DO_NOTHING,
        blank=True,
        null=True,
    )
    subtema = models.ForeignKey(
        "academico.Subtema",
        db_column="id_subtema",
        on_delete=models.DO_NOTHING,
        blank=True,
        null=True,
    )
    tipo = models.CharField(max_length=20, choices=TIPO_CHOICES)
    meta_preguntas = models.IntegerField(default=10)
    revisado_coordinacion = models.BooleanField(default=False)
    activo = models.BooleanField(default=True)
    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)
    usuario_updated = models.ForeignKey(
        "auth.User",
        db_column="id_usuario_updated",
        on_delete=models.DO_NOTHING,
        blank=True,
        null=True,
        related_name="bancos_pregunta_actualizados",
    )

    class Meta:
        db_table = '"academico"."banco_pregunta"'
        ordering = ["asignatura", "tema", "tipo"]

    def __str__(self):
        return f"{self.asignatura} - {self.get_tipo_display()}"


class Pregunta(models.Model):
    DIFICULTAD_CHOICES = (
        ("facil", "Facil"),
        ("media", "Media"),
        ("dificil", "Dificil"),
    )

    ESTADO_CHOICES = (
        ("borrador", "Borrador"),
        ("revision", "En revision"),
        ("aprobada", "Aprobada"),
        ("rechazada", "Rechazada"),
    )

    banco_pregunta = models.ForeignKey(
        BancoPregunta,
        db_column="id_banco_pregunta",
        on_delete=models.DO_NOTHING,
        related_name="preguntas",
    )
    creado_por = models.ForeignKey(
        "core.Partner",
        db_column="id_creado_por",
        on_delete=models.DO_NOTHING,
        related_name="preguntas_creadas",
    )
    enunciado = models.TextField()
    respuestas = models.JSONField(default=list, blank=True)
    respuesta_correcta = models.TextField(blank=True, null=True)
    explicacion = models.TextField(blank=True, null=True)
    dificultad = models.CharField(max_length=20, choices=DIFICULTAD_CHOICES, default="media")
    estado = models.CharField(max_length=20, choices=ESTADO_CHOICES, default="borrador")
    revisado_por = models.ForeignKey(
        "core.Partner",
        db_column="id_revisado_por",
        on_delete=models.DO_NOTHING,
        blank=True,
        null=True,
        related_name="preguntas_revisadas",
    )
    fecha_revision = models.DateTimeField(blank=True, null=True)
    notas_revision = models.TextField(blank=True, null=True)
    activo = models.BooleanField(default=True)
    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)
    usuario_updated = models.ForeignKey(
        "auth.User",
        db_column="id_usuario_updated",
        on_delete=models.DO_NOTHING,
        blank=True,
        null=True,
        related_name="preguntas_actualizadas",
    )

    class Meta:
        db_table = '"academico"."pregunta"'
        ordering = ["banco_pregunta", "-created"]

    def __str__(self):
        return self.enunciado[:80]


class Asistencia(models.Model):
    ESTADO_CHOICES = (
        ("presente", "Presente"),
        ("ausente", "Ausente"),
        ("atraso", "Atraso"),
        ("justificado", "Justificado"),
    )

    planificacion_clase = models.ForeignKey(
        PlanificacionClase,
        db_column="id_planificacion_clase",
        on_delete=models.DO_NOTHING,
        related_name="asistencias",
    )
    estudiante = models.ForeignKey(
        "core.Partner",
        db_column="id_estudiante",
        on_delete=models.DO_NOTHING,
        related_name="asistencias",
    )
    estado = models.CharField(max_length=20, choices=ESTADO_CHOICES)
    observacion = models.TextField(blank=True, null=True)
    registrado_por = models.ForeignKey(
        "core.Partner",
        db_column="id_registrado_por",
        on_delete=models.DO_NOTHING,
        blank=True,
        null=True,
    )
    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)
    usuario_updated = models.ForeignKey(
        "auth.User",
        db_column="id_usuario_updated",
        on_delete=models.DO_NOTHING,
        blank=True,
        null=True,
        related_name="asistencias_actualizadas",
    )

    class Meta:
        db_table = '"academico"."asistencia"'
        unique_together = (("planificacion_clase", "estudiante"),)
        ordering = ["planificacion_clase", "estudiante"]

    def __str__(self):
        return f"{self.estudiante} - {self.estado}"


class Evaluacion(models.Model):
    TIPO_CHOICES = (
        ("proceso", "Proceso"),
        ("final", "Final"),
        ("simulador", "Simulador"),
    )

    empresa = models.ForeignKey(
        "core.Empresa",
        db_column="id_empresa",
        on_delete=models.DO_NOTHING,
    )
    planificacion_clase = models.ForeignKey(
        PlanificacionClase,
        db_column="id_planificacion_clase",
        on_delete=models.DO_NOTHING,
        blank=True,
        null=True,
    )
    asignatura = models.ForeignKey(
        Asignatura,
        db_column="id_asignatura",
        on_delete=models.DO_NOTHING,
    )
    tema = models.ForeignKey(
        "academico.Tema",
        db_column="id_tema",
        on_delete=models.DO_NOTHING,
        blank=True,
        null=True,
    )
    titulo = models.CharField(max_length=180)
    tipo = models.CharField(max_length=20, choices=TIPO_CHOICES, default="proceso")
    fecha = models.DateField()
    puntaje_maximo = models.DecimalField(max_digits=5, decimal_places=2, default=10)
    creado_por = models.ForeignKey(
        "core.Partner",
        db_column="id_creado_por",
        on_delete=models.DO_NOTHING,
        blank=True,
        null=True,
    )
    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)
    usuario_updated = models.ForeignKey(
        "auth.User",
        db_column="id_usuario_updated",
        on_delete=models.DO_NOTHING,
        blank=True,
        null=True,
        related_name="evaluaciones_actualizadas",
    )

    class Meta:
        db_table = '"academico"."evaluacion"'
        ordering = ["-fecha", "asignatura"]

    def __str__(self):
        return self.titulo


class EvaluacionResultado(models.Model):
    evaluacion = models.ForeignKey(
        Evaluacion,
        db_column="id_evaluacion",
        on_delete=models.DO_NOTHING,
        related_name="resultados",
    )
    estudiante = models.ForeignKey(
        "core.Partner",
        db_column="id_estudiante",
        on_delete=models.DO_NOTHING,
        related_name="evaluacion_resultados",
    )
    nota = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    observacion = models.TextField(blank=True, null=True)
    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)
    usuario_updated = models.ForeignKey(
        "auth.User",
        db_column="id_usuario_updated",
        on_delete=models.DO_NOTHING,
        blank=True,
        null=True,
        related_name="evaluacion_resultados_actualizados",
    )

    class Meta:
        db_table = '"academico"."evaluacion_resultado"'
        unique_together = (("evaluacion", "estudiante"),)
        ordering = ["evaluacion", "estudiante"]

    def __str__(self):
        return f"{self.estudiante} - {self.nota}"


class Curso(models.Model):
    id = models.BigAutoField(primary_key=True)
    nombre = models.CharField(max_length=150)
    activo = models.BooleanField(default=True)
    descripcion = models.TextField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    usuario_updated = models.ForeignKey(
        "auth.User",
        db_column="id_usuario_updated",
        on_delete=models.DO_NOTHING,
        blank=True,
        null=True,
        related_name="academico_cursos_actualizados",
    )

    class Meta:
        db_table = '"academico"."curso"'
        ordering = ["nombre"]

    def __str__(self):
        return self.nombre


class Aula(models.Model):
    id = models.BigAutoField(primary_key=True)
    nombre = models.CharField(max_length=100)
    descripcion = models.TextField(blank=True, null=True)

    class Meta:
        db_table = '"academico"."aula"'
        ordering = ["nombre"]

    def __str__(self):
        return self.nombre


class AulaCurso(models.Model):
    id = models.BigAutoField(primary_key=True)
    aula = models.ForeignKey(
        Aula,
        db_column="id_aula",
        on_delete=models.RESTRICT,
        related_name="aula_cursos",
    )
    curso = models.ForeignKey(
        Curso,
        db_column="id_curso",
        on_delete=models.RESTRICT,
        related_name="aula_cursos",
    )
    nombre = models.CharField(max_length=150, blank=True, null=True)
    descripcion = models.TextField(blank=True, null=True)

    class Meta:
        db_table = '"academico"."aula_curso"'
        unique_together = (("aula", "curso"),)
        ordering = ["aula", "curso"]

    def __str__(self):
        return self.nombre or f"{self.aula} - {self.curso}"


class Dia(models.Model):
    id = models.BigAutoField(primary_key=True)
    dia = models.CharField(max_length=20, unique=True)

    class Meta:
        db_table = '"academico"."dia"'
        ordering = ["id"]

    def __str__(self):
        return self.dia


class Horario(models.Model):
    id = models.BigAutoField(primary_key=True)
    hora_inicio = models.TimeField()
    hora_fin = models.TimeField()

    class Meta:
        db_table = '"academico"."horario"'
        ordering = ["hora_inicio", "hora_fin"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(hora_fin__gt=models.F("hora_inicio")),
                name="chk_horario_horas",
            ),
        ]

    def clean(self):
        super().clean()
        if self.hora_inicio and self.hora_fin and self.hora_fin <= self.hora_inicio:
            raise ValidationError({"hora_fin": "La hora fin debe ser mayor que la hora inicio."})

    def __str__(self):
        return f"{self.hora_inicio} - {self.hora_fin}"


class HorarioDia(models.Model):
    id = models.BigAutoField(primary_key=True)
    dia = models.ForeignKey(
        Dia,
        db_column="id_dia",
        on_delete=models.CASCADE,
        related_name="horario_dias",
    )
    horario = models.ForeignKey(
        Horario,
        db_column="id_horario",
        on_delete=models.CASCADE,
        related_name="horario_dias",
    )

    class Meta:
        db_table = '"academico"."horario_dia"'
        unique_together = (("dia", "horario"),)
        ordering = ["dia", "horario"]

    def __str__(self):
        return f"{self.dia} {self.horario}"


class HorarioAulaCurso(models.Model):
    id = models.BigAutoField(primary_key=True)
    aula_curso = models.ForeignKey(
        AulaCurso,
        db_column="id_aula_curso",
        on_delete=models.CASCADE,
        related_name="horario_aula_cursos",
    )
    horario_dia = models.ForeignKey(
        HorarioDia,
        db_column="id_horario_dia",
        on_delete=models.CASCADE,
        related_name="horario_aula_cursos",
    )
    fecha = models.DateField(blank=True, null=True)

    class Meta:
        db_table = '"academico"."horario_aula_curso"'
        ordering = ["aula_curso", "horario_dia", "fecha"]
        constraints = [
            models.UniqueConstraint(
                fields=["aula_curso", "horario_dia"],
                condition=models.Q(fecha__isnull=True),
                name="uq_horario_aula_curso_periodo",
            ),
            models.UniqueConstraint(
                fields=["aula_curso", "horario_dia", "fecha"],
                condition=models.Q(fecha__isnull=False),
                name="uq_horario_aula_curso_fecha",
            ),
        ]

    def __str__(self):
        return f"{self.aula_curso} - {self.horario_dia}"


class HorarioAulaCursoExclusion(models.Model):
    id = models.BigAutoField(primary_key=True)
    horario_aula_curso = models.ForeignKey(
        HorarioAulaCurso,
        db_column="id_horario_aula_curso",
        on_delete=models.CASCADE,
        related_name="exclusiones",
    )
    fecha = models.DateField()

    class Meta:
        db_table = '"academico"."horario_aula_curso_exclusion"'
        ordering = ["horario_aula_curso", "fecha"]
        constraints = [
            models.UniqueConstraint(
                fields=["horario_aula_curso", "fecha"],
                name="uq_horario_aula_curso_exclusion_fecha",
            ),
        ]

    def __str__(self):
        return f"{self.horario_aula_curso} - excluido {self.fecha}"


class Materia(models.Model):
    id = models.BigAutoField(primary_key=True)
    nombre = models.CharField(max_length=150)
    nombre_corto = models.CharField(max_length=50, blank=True, null=True)
    color = models.CharField(max_length=7, default="#2563eb")
    descripcion = models.TextField(blank=True, null=True)

    class Meta:
        db_table = '"academico"."materia"'
        ordering = ["nombre"]

    def __str__(self):
        return self.nombre


class MateriaCurso(models.Model):
    id = models.BigAutoField(primary_key=True)
    materia = models.ForeignKey(
        Materia,
        db_column="id_materia",
        on_delete=models.RESTRICT,
        related_name="materia_cursos",
    )
    grupo = models.ForeignKey(
        Curso,
        db_column="id_grupo",
        on_delete=models.CASCADE,
        related_name="materia_cursos",
    )

    class Meta:
        db_table = '"academico"."materia_curso"'
        unique_together = (("materia", "grupo"),)
        ordering = ["grupo", "materia"]

    def __str__(self):
        return f"{self.grupo} - {self.materia}"


class MateriaHorario(models.Model):
    id = models.BigAutoField(primary_key=True)
    materia_grupo = models.ForeignKey(
        MateriaCurso,
        db_column="id_materia_grupo",
        on_delete=models.CASCADE,
        related_name="materia_horarios",
    )
    horario_aula_curso = models.ForeignKey(
        HorarioAulaCurso,
        db_column="id_horario_aula_curso",
        on_delete=models.CASCADE,
        related_name="materia_horarios",
    )

    class Meta:
        db_table = '"academico"."materia_horario"'
        unique_together = (("materia_grupo", "horario_aula_curso"),)
        ordering = ["materia_grupo", "horario_aula_curso"]

    def __str__(self):
        return f"{self.materia_grupo} - {self.horario_aula_curso}"


class Periodo(models.Model):
    ESTADO_CHOICES = (
        ("activo", "Activo"),
        ("cerrado", "Cerrado"),
    )

    id = models.BigAutoField(primary_key=True)
    nombre = models.CharField(max_length=150)
    fecha_inicio = models.DateField()
    fecha_fin = models.DateField()
    estado = models.CharField(max_length=20, choices=ESTADO_CHOICES, default="activo")

    class Meta:
        db_table = '"academico"."periodo"'
        ordering = ["-fecha_inicio", "nombre"]
        permissions = [
            ("close_periodo", "Puede cerrar periodos academicos"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(fecha_fin__gte=models.F("fecha_inicio")),
                name="chk_periodo_fechas",
            ),
        ]

    def clean(self):
        super().clean()
        if self.fecha_inicio and self.fecha_fin and self.fecha_fin < self.fecha_inicio:
            raise ValidationError({"fecha_fin": "La fecha fin debe ser mayor o igual que la fecha inicio."})

    def __str__(self):
        return self.nombre


class CursoPeriodo(models.Model):
    id = models.BigAutoField(primary_key=True)
    curso = models.ForeignKey(
        Curso,
        db_column="id_curso",
        on_delete=models.CASCADE,
        related_name="curso_periodos",
    )
    periodo = models.ForeignKey(
        Periodo,
        db_column="id_periodo",
        on_delete=models.RESTRICT,
        related_name="curso_periodos",
    )

    class Meta:
        db_table = '"academico"."curso_periodo"'
        unique_together = (("curso", "periodo"),)
        ordering = ["periodo", "curso"]

    def __str__(self):
        return f"{self.curso} - {self.periodo}"


class Clase(models.Model):
    ESTADO_PLANIFICACION_CHOICES = (
        ("pendiente", "Pendiente"),
        ("revision", "En revision"),
        ("aprobada", "Aprobada"),
        ("rechazada", "Rechazada"),
    )

    id = models.BigAutoField(primary_key=True)
    horario_aula_curso = models.ForeignKey(
        HorarioAulaCurso,
        db_column="id_horario_aula_curso",
        on_delete=models.CASCADE,
        related_name="clases",
    )
    temas = models.ManyToManyField(
        "academico.Tema",
        through="academico.ClaseTema",
        blank=True,
        related_name="clases_asignadas",
    )
    materia_curso = models.ForeignKey(
        MateriaCurso,
        db_column="id_materia_curso",
        on_delete=models.RESTRICT,
        related_name="clases",
    )
    docente = models.ForeignKey(
        "core.Partner",
        db_column="id_docente",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="clases_asignadas",
    )
    docente_override = models.BooleanField(default=False)
    fecha = models.DateField()
    tema = models.ForeignKey(
        "academico.Tema",
        db_column="id_tema",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="clases",
    )
    subtema = models.ForeignKey(
        "academico.Subtema",
        db_column="id_subtema",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="clases",
    )
    subtemas = models.ManyToManyField(
        "academico.Subtema",
        through="academico.ClaseSubtema",
        blank=True,
        related_name="clases_asignadas",
    )
    descripcion = models.TextField(blank=True, null=True)
    competencias = models.ManyToManyField(
        "academico.Competencia",
        blank=True,
        related_name="clases",
    )
    estrategias = models.ManyToManyField(
        "academico.Estrategia",
        blank=True,
        related_name="clases",
    )
    recursos = models.ManyToManyField(
        "academico.Recurso",
        through="academico.ClaseRecurso",
        blank=True,
        related_name="clases",
    )
    revision_tema_ok = models.BooleanField(default=False)
    revision_detalle_ok = models.BooleanField(default=False)
    revision_competencias_ok = models.BooleanField(default=False)
    revision_estrategias_ok = models.BooleanField(default=False)
    revision_recursos_ok = models.BooleanField(default=False)
    estado_planificacion = models.CharField(
        max_length=20,
        choices=ESTADO_PLANIFICACION_CHOICES,
        default="pendiente",
    )
    notas_revision = models.TextField(blank=True, null=True)
    observaciones_revision = models.JSONField(default=dict, blank=True)
    revisado_por = models.ForeignKey(
        "core.Partner",
        db_column="id_revisado_por",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="clases_revisadas",
    )
    fecha_revision = models.DateTimeField(blank=True, null=True)
    asistencia_cerrada = models.BooleanField(default=False)
    asistencia_cierre_automatico = models.BooleanField(default=False)
    asistencia_cerrada_por = models.ForeignKey(
        "core.Partner",
        db_column="id_asistencia_cerrada_por",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="clases_asistencia_cerradas",
    )
    fecha_cierre_asistencia = models.DateTimeField(blank=True, null=True)

    class Meta:
        db_table = '"academico"."clase"'
        unique_together = (("horario_aula_curso", "fecha"),)
        ordering = ["fecha", "horario_aula_curso"]
        permissions = [
            ("delete_scheduled_clase", "Puede eliminar una clase del horario y sus datos relacionados"),
            ("view_general_clase", "Puede ver el horario general"),
            ("view_informe_mensual_docente_clase", "Puede ver el informe mensual docente"),
        ]

    def __str__(self):
        return f"{self.fecha} - {self.horario_aula_curso} - {self.materia_curso}"

    def get_subtemas_planificados(self):
        if not self.pk:
            return []
        subtemas = [
            item.subtema
            for item in self.clase_subtemas.select_related("subtema").order_by(
                "orden",
                "subtema__orden",
                "subtema__nombre",
            )
        ]
        if not subtemas and self.subtema_id:
            return [self.subtema]
        return subtemas

    def get_temas_planificados(self):
        if not self.pk:
            return []
        temas = [
            item.tema
            for item in self.clase_temas.select_related("tema").order_by(
                "orden",
                "tema__orden",
                "tema__nombre",
            )
        ]
        if not temas and self.tema_id:
            return [self.tema]
        return temas

    def get_temas_label(self):
        return ", ".join(str(tema) for tema in self.get_temas_planificados())

    def has_tema_planificado(self, tema):
        if not tema:
            return False
        return self.tema_id == tema.pk or self.clase_temas.filter(tema=tema).exists()

    def sync_temas_planificados(self, temas):
        selected = {}
        for tema in temas:
            if tema and tema.pk not in selected:
                selected[tema.pk] = tema
        selected_temas = list(selected.values())
        selected_ids = list(selected.keys())

        self.clase_temas.exclude(tema_id__in=selected_ids).delete()
        for order, tema in enumerate(selected_temas, start=1):
            relation, created = self.clase_temas.get_or_create(
                tema=tema,
                defaults={"orden": order},
            )
            if not created and relation.orden != order:
                relation.orden = order
                relation.save(update_fields=["orden"])

        first_tema_id = selected_ids[0] if selected_ids else None
        if self.tema_id != first_tema_id:
            self.tema_id = first_tema_id
            self.save(update_fields=["tema"])

    def get_subtemas_label(self):
        subtemas = self.get_subtemas_planificados()
        return ", ".join(str(subtema) for subtema in subtemas)

    def sync_subtemas_planificados(self, subtemas):
        selected = {}
        for subtema in subtemas:
            if subtema and subtema.pk not in selected:
                selected[subtema.pk] = subtema
        selected_subtemas = list(selected.values())
        selected_ids = list(selected.keys())

        self.clase_subtemas.exclude(subtema_id__in=selected_ids).delete()
        for order, subtema in enumerate(selected_subtemas, start=1):
            relation, created = self.clase_subtemas.get_or_create(
                subtema=subtema,
                defaults={"orden": order},
            )
            if not created and relation.orden != order:
                relation.orden = order
                relation.save(update_fields=["orden"])

        first_subtema_id = selected_ids[0] if selected_ids else None
        if self.subtema_id != first_subtema_id:
            self.subtema_id = first_subtema_id
            self.save(update_fields=["subtema"])

    def get_estrategias_planificadas(self):
        if not self.pk:
            return []
        selected_by_id = {item.pk: item for item in self.estrategias.all()}
        ordered = []
        ordered_ids = set()
        for relation in self.clase_estrategias_orden.select_related("estrategia").order_by(
            "orden",
            "pk",
        ):
            estrategia = selected_by_id.get(relation.estrategia_id)
            if estrategia and estrategia.pk not in ordered_ids:
                ordered.append(estrategia)
                ordered_ids.add(estrategia.pk)
        ordered.extend(
            sorted(
                (item for item in selected_by_id.values() if item.pk not in ordered_ids),
                key=lambda item: (item.nombre.casefold(), item.pk),
            )
        )
        return ordered

    def sync_estrategias_orden(self, estrategia_ids):
        ordered_ids = []
        for value in estrategia_ids:
            estrategia_id = getattr(value, "pk", value)
            if estrategia_id and estrategia_id not in ordered_ids:
                ordered_ids.append(estrategia_id)

        self.clase_estrategias_orden.exclude(estrategia_id__in=ordered_ids).delete()
        for order, estrategia_id in enumerate(ordered_ids, start=1):
            relation, created = self.clase_estrategias_orden.get_or_create(
                estrategia_id=estrategia_id,
                defaults={"orden": order},
            )
            if not created and relation.orden != order:
                relation.orden = order
                relation.save(update_fields=["orden"])


class ClaseSubtema(models.Model):
    id = models.BigAutoField(primary_key=True)
    clase = models.ForeignKey(
        Clase,
        db_column="id_clase",
        on_delete=models.CASCADE,
        related_name="clase_subtemas",
    )
    subtema = models.ForeignKey(
        "academico.Subtema",
        db_column="id_subtema",
        on_delete=models.CASCADE,
        related_name="clase_subtemas",
    )
    orden = models.IntegerField(default=1)

    class Meta:
        db_table = '"academico"."clase_subtema"'
        unique_together = (("clase", "subtema"),)
        ordering = ["clase", "orden", "subtema"]

    def __str__(self):
        return f"{self.clase} - {self.subtema}"


class ClaseTema(models.Model):
    id = models.BigAutoField(primary_key=True)
    clase = models.ForeignKey(
        Clase,
        db_column="id_clase",
        on_delete=models.CASCADE,
        related_name="clase_temas",
    )
    tema = models.ForeignKey(
        "academico.Tema",
        db_column="id_tema",
        on_delete=models.CASCADE,
        related_name="clase_temas",
    )
    orden = models.IntegerField(default=1)

    class Meta:
        db_table = '"academico"."clase_tema"'
        unique_together = (("clase", "tema"),)
        ordering = ["clase", "orden", "tema"]

    def __str__(self):
        return f"{self.clase} - {self.tema}"


class ClaseEstrategiaOrden(models.Model):
    id = models.BigAutoField(primary_key=True)
    clase = models.ForeignKey(
        Clase,
        db_column="id_clase",
        on_delete=models.CASCADE,
        related_name="clase_estrategias_orden",
    )
    estrategia = models.ForeignKey(
        "academico.Estrategia",
        db_column="id_estrategia",
        on_delete=models.CASCADE,
        related_name="clase_estrategias_orden",
    )
    orden = models.PositiveIntegerField(default=1)

    class Meta:
        db_table = '"academico"."clase_estrategia_orden"'
        unique_together = (("clase", "estrategia"),)
        ordering = ["clase", "orden", "pk"]

    def __str__(self):
        return f"{self.clase} - {self.estrategia} ({self.orden})"


def clase_recurso_upload_path(instance, filename):
    nombre = filename.replace("\\", "/").rsplit("/", 1)[-1]
    materia_id = instance.clase.materia_curso.materia_id
    return f"academico/bolsa_recursos/materia_{materia_id}/{uuid.uuid4().hex}_{nombre}"


class ClaseRecurso(models.Model):
    id = models.BigAutoField(primary_key=True)
    clase = models.ForeignKey(
        Clase,
        db_column="id_clase",
        on_delete=models.CASCADE,
        related_name="clase_recursos",
    )
    recurso = models.ForeignKey(
        "academico.Recurso",
        db_column="id_recurso",
        on_delete=models.CASCADE,
        related_name="clase_recursos",
    )
    archivo = models.FileField(upload_to=clase_recurso_upload_path, storage=BolsaRecursosStorage(), max_length=255, blank=True, null=True)

    class Meta:
        db_table = '"academico"."clase_recurso"'
        unique_together = (("clase", "recurso"),)
        ordering = ["clase", "recurso"]

    def __str__(self):
        return f"{self.clase} - {self.recurso}"


class ProfesorMateriaCurso(models.Model):
    id = models.BigAutoField(primary_key=True)
    partner = models.ForeignKey(
        "core.Partner",
        db_column="id_partner",
        on_delete=models.RESTRICT,
        related_name="profesor_materia_cursos",
    )
    materia_curso = models.ForeignKey(
        MateriaCurso,
        db_column="id_materia_curso",
        on_delete=models.CASCADE,
        related_name="profesor_materia_cursos",
    )
    auto_generada_por_clases = models.BooleanField(default=False)

    class Meta:
        db_table = '"academico"."profesor_materia_curso"'
        unique_together = (("partner", "materia_curso"),)
        ordering = ["materia_curso", "partner"]

    def __str__(self):
        return f"{self.partner} - {self.materia_curso}"


class GrupoEstudiante(models.Model):
    ESTADO_CHOICES = (
        ("activo", "Activo"),
        ("finalizado", "Finalizado"),
        ("retirado", "Retirado"),
        ("trasladado", "Trasladado"),
    )

    id = models.BigAutoField(primary_key=True)
    ficha_inscripcion = models.ForeignKey(
        "matricula.FichaInscripcion",
        db_column="id_ficha_inscripcion",
        on_delete=models.CASCADE,
        related_name="asignaciones_grupo",
    )
    estudiante = models.ForeignKey(
        "core.Partner",
        db_column="id_estudiante",
        on_delete=models.RESTRICT,
        related_name="grupo_asignaciones",
    )
    grupo = models.ForeignKey(
        Curso,
        db_column="id_grupo",
        on_delete=models.CASCADE,
        related_name="estudiantes_asignados",
    )
    periodo = models.ForeignKey(
        Periodo,
        db_column="id_periodo",
        on_delete=models.RESTRICT,
        related_name="asignaciones_estudiantes",
        blank=True,
        null=True,
    )
    fecha_asignacion = models.DateField(default=timezone.localdate)
    fecha_fin = models.DateField(blank=True, null=True)
    estado = models.CharField(max_length=20, choices=ESTADO_CHOICES, default="activo")
    observacion = models.TextField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    usuario_updated = models.ForeignKey(
        "auth.User",
        db_column="id_usuario_updated",
        on_delete=models.DO_NOTHING,
        blank=True,
        null=True,
        related_name="grupo_estudiantes_actualizados",
    )

    class Meta:
        db_table = '"academico"."grupo_estudiante"'
        ordering = ["periodo", "grupo", "estudiante__apellido", "estudiante__nombre"]
        constraints = [
            models.UniqueConstraint(
                fields=["ficha_inscripcion", "periodo"],
                condition=models.Q(periodo__isnull=False, estado="activo"),
                name="uq_grupo_estudiante_activo_periodo",
            ),
            models.UniqueConstraint(
                fields=["ficha_inscripcion"],
                condition=models.Q(periodo__isnull=True, estado="activo"),
                name="uq_grupo_estudiante_activo_sin_periodo",
            ),
        ]

    def clean(self):
        super().clean()
        if self.estudiante_id and not self.estudiante.es_estudiante:
            raise ValidationError({"estudiante": "Solo se pueden asignar estudiantes."})
        if (
            self.ficha_inscripcion_id
            and self.estudiante_id
            and self.ficha_inscripcion.estudiante_id != self.estudiante_id
        ):
            raise ValidationError({"estudiante": "El estudiante debe coincidir con la ficha seleccionada."})
        if self.grupo_id and self.periodo_id and not CursoPeriodo.objects.filter(
            curso_id=self.grupo_id,
            periodo_id=self.periodo_id,
        ).exists():
            raise ValidationError({"periodo": "El periodo no corresponde al grupo seleccionado."})
        if self.periodo_id and self.estado == "activo" and self.periodo.estado == "cerrado":
            raise ValidationError({"periodo": "No se puede activar una asignación en un periodo cerrado."})
        if self.fecha_fin and self.fecha_asignacion and self.fecha_fin < self.fecha_asignacion:
            raise ValidationError({"fecha_fin": "La fecha final no puede ser anterior a la asignación."})

    def save(self, *args, **kwargs):
        if self.ficha_inscripcion_id and not self.estudiante_id:
            self.estudiante = self.ficha_inscripcion.estudiante
        if self.grupo_id and not self.periodo_id:
            curso_periodo = (
                CursoPeriodo.objects.filter(curso_id=self.grupo_id)
                .select_related("periodo")
                .order_by("-periodo__fecha_inicio", "-pk")
                .first()
            )
            if curso_periodo:
                self.periodo = curso_periodo.periodo
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.estudiante} - {self.grupo}"


class GrupoEstudianteTraslado(models.Model):
    id = models.BigAutoField(primary_key=True)
    asignacion_origen = models.ForeignKey(
        GrupoEstudiante,
        db_column="id_asignacion_origen",
        on_delete=models.PROTECT,
        related_name="traslados_salida",
    )
    asignacion_destino = models.ForeignKey(
        GrupoEstudiante,
        db_column="id_asignacion_destino",
        on_delete=models.PROTECT,
        related_name="traslados_entrada",
    )
    fecha_traslado = models.DateField(default=timezone.localdate)
    motivo = models.TextField(blank=True, null=True)
    usuario = models.ForeignKey(
        "auth.User",
        db_column="id_usuario",
        on_delete=models.DO_NOTHING,
        blank=True,
        null=True,
        related_name="traslados_grupo_estudiante",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = '"academico"."grupo_estudiante_traslado"'
        ordering = ["-fecha_traslado", "-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["asignacion_origen", "asignacion_destino"],
                name="uq_grupo_estudiante_traslado",
            ),
        ]

    def clean(self):
        super().clean()
        if not self.asignacion_origen_id or not self.asignacion_destino_id:
            return
        if self.asignacion_origen_id == self.asignacion_destino_id:
            raise ValidationError("Las asignaciones de origen y destino deben ser diferentes.")
        if self.asignacion_origen.estudiante_id != self.asignacion_destino.estudiante_id:
            raise ValidationError("El traslado debe pertenecer al mismo estudiante.")
        if self.asignacion_origen.grupo_id == self.asignacion_destino.grupo_id:
            raise ValidationError("El grupo destino debe ser diferente al grupo origen.")

    def __str__(self):
        return (
            f"{self.asignacion_origen.estudiante}: "
            f"{self.asignacion_origen.grupo} -> {self.asignacion_destino.grupo}"
        )


class ClaseEstudianteMovimiento(models.Model):
    id = models.BigAutoField(primary_key=True)
    asignacion = models.ForeignKey(
        GrupoEstudiante,
        db_column="id_grupo_estudiante",
        on_delete=models.CASCADE,
        related_name="movimientos_clase",
    )
    clase_origen = models.ForeignKey(
        Clase,
        db_column="id_clase_origen",
        on_delete=models.CASCADE,
        related_name="movimientos_salida",
    )
    clase_destino = models.ForeignKey(
        Clase,
        db_column="id_clase_destino",
        on_delete=models.CASCADE,
        related_name="movimientos_entrada",
    )
    fecha_inicio = models.DateField(default=timezone.localdate)
    motivo = models.TextField(blank=True, null=True)
    activo = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    usuario_updated = models.ForeignKey(
        "auth.User",
        db_column="id_usuario_updated",
        on_delete=models.DO_NOTHING,
        blank=True,
        null=True,
        related_name="movimientos_clase_actualizados",
    )

    class Meta:
        db_table = '"academico"."clase_estudiante_movimiento"'
        unique_together = (("asignacion", "clase_origen"),)
        ordering = ["-created_at"]

    def clean(self):
        super().clean()
        if self.clase_origen_id and self.clase_destino_id and self.clase_origen_id == self.clase_destino_id:
            raise ValidationError({"clase_destino": "La clase destino debe ser distinta a la clase origen."})
        if not self.asignacion_id or not self.clase_origen_id or not self.clase_destino_id:
            return
        if self.clase_origen.materia_curso.materia_id != self.clase_destino.materia_curso.materia_id:
            raise ValidationError({"clase_destino": "Solo puedes mover entre grupos que tengan la misma materia."})
        if self.clase_origen.materia_curso_id == self.clase_destino.materia_curso_id:
            raise ValidationError({"clase_destino": "Selecciona una clase destino de otro grupo."})
        if self.clase_origen.materia_curso.grupo_id != self.asignacion.grupo_id:
            raise ValidationError({"clase_origen": "La clase origen no pertenece al grupo del estudiante."})
        if self.activo:
            active_duplicates = ClaseEstudianteMovimiento.objects.filter(
                asignacion=self.asignacion,
                clase_origen__materia_curso=self.clase_origen.materia_curso,
                activo=True,
            ).exclude(pk=self.pk)
            if active_duplicates.exists():
                raise ValidationError({"clase_origen": "El estudiante ya tiene un cambio activo para esta materia."})

    def __str__(self):
        return f"{self.asignacion.estudiante} - {self.clase_origen} -> {self.clase_destino}"


class ClaseAsistencia(models.Model):
    ESTADO_CHOICES = Asistencia.ESTADO_CHOICES

    id = models.BigAutoField(primary_key=True)
    clase = models.ForeignKey(
        Clase,
        db_column="id_clase",
        on_delete=models.CASCADE,
        related_name="asistencias_clase",
    )
    estudiante = models.ForeignKey(
        "core.Partner",
        db_column="id_estudiante",
        on_delete=models.RESTRICT,
        related_name="asistencias_clase",
    )
    estado = models.CharField(max_length=20, choices=ESTADO_CHOICES, default="presente")
    observacion = models.TextField(blank=True, null=True)
    registrado_por = models.ForeignKey(
        "core.Partner",
        db_column="id_registrado_por",
        on_delete=models.DO_NOTHING,
        blank=True,
        null=True,
        related_name="asistencias_clase_registradas",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    usuario_updated = models.ForeignKey(
        "auth.User",
        db_column="id_usuario_updated",
        on_delete=models.DO_NOTHING,
        blank=True,
        null=True,
        related_name="asistencias_clase_actualizadas",
    )

    class Meta:
        db_table = '"academico"."clase_asistencia"'
        unique_together = (("clase", "estudiante"),)
        ordering = ["clase", "estudiante__nombre"]
        permissions = (("edit_closed_claseasistencia", "Puede editar asistencias cerradas"),)

    def __str__(self):
        return f"{self.clase} - {self.estudiante} - {self.estado}"


class ClaseHoraDocente(models.Model):
    ESTADO_CHOICES = (
        ("pendiente", "Pendiente"),
        ("asistio", "Asistio"),
        ("reemplazo", "Reemplazo"),
        ("no_asistio", "No asistio"),
        ("suspendida", "Suspendida"),
    )

    id = models.BigAutoField(primary_key=True)
    clase = models.OneToOneField(
        Clase,
        db_column="id_clase",
        on_delete=models.CASCADE,
        related_name="hora_docente",
    )
    docente = models.ForeignKey(
        "core.Partner",
        db_column="id_docente",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="horas_docente",
    )
    docente_reemplazado = models.ForeignKey(
        "core.Partner",
        db_column="id_docente_reemplazado",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="horas_docente_reemplazadas",
    )
    estado = models.CharField(max_length=20, choices=ESTADO_CHOICES, default="pendiente")
    horas = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    observacion = models.TextField(blank=True, null=True)
    registrado_por = models.ForeignKey(
        "auth.User",
        db_column="id_registrado_por",
        on_delete=models.DO_NOTHING,
        blank=True,
        null=True,
        related_name="horas_docente_registradas",
    )
    fecha_registro = models.DateTimeField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    usuario_updated = models.ForeignKey(
        "auth.User",
        db_column="id_usuario_updated",
        on_delete=models.DO_NOTHING,
        blank=True,
        null=True,
        related_name="horas_docente_actualizadas",
    )

    class Meta:
        db_table = '"academico"."clase_hora_docente"'
        ordering = ["clase"]
        permissions = (
            ("access_clasehoradocente", "Puede acceder a horas docente"),
            ("report_clasehoradocente", "Puede ver reporte de horas docente"),
        )

    def clean(self):
        super().clean()
        if self.horas is not None and self.horas < Decimal("0"):
            raise ValidationError({"horas": "Las horas no pueden ser negativas."})
        try:
            duration_to_minutes(self.horas)
        except ValueError as exc:
            raise ValidationError({"horas": str(exc)}) from None
        if self.estado in {"asistio", "reemplazo"} and not self.docente_id:
            raise ValidationError({"docente": "Selecciona el docente que dio la clase."})
        if (
            self.estado == "reemplazo"
            and self.docente_id
            and self.docente_reemplazado_id
            and self.docente_id == self.docente_reemplazado_id
        ):
            raise ValidationError({"docente": "El reemplazo debe ser distinto al docente original."})

    def __str__(self):
        return f"{self.clase} - {self.docente} - {self.horas}"


class PlanificacionDocente(models.Model):
    id = models.BigAutoField(primary_key=True)
    materia_curso = models.ForeignKey(
        MateriaCurso,
        db_column="id_materia_curso",
        on_delete=models.CASCADE,
        related_name="planificaciones",
    )
    nombre = models.CharField(max_length=200)
    descripcion = models.TextField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = '"academico"."planificacion"'
        ordering = ["materia_curso", "nombre"]

    def __str__(self):
        return self.nombre


class PlanificacionTema(models.Model):
    id = models.BigAutoField(primary_key=True)
    profesor_materia_curso = models.ForeignKey(
        ProfesorMateriaCurso,
        db_column="id_profesor_materia_curso",
        on_delete=models.CASCADE,
        related_name="planificaciones_tema",
    )
    tema = models.ForeignKey(
        "academico.Tema",
        db_column="id_tema",
        on_delete=models.CASCADE,
        related_name="planificaciones_tema",
    )
    nombre = models.CharField(max_length=220)
    descripcion = models.TextField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = '"academico"."planificacion_tema"'
        unique_together = (("profesor_materia_curso", "tema"),)
        ordering = ["profesor_materia_curso", "tema__orden", "tema__nombre"]

    def __str__(self):
        return self.nombre


class MateriaTema(models.Model):
    id = models.BigAutoField(primary_key=True)
    materia = models.ForeignKey(
        Materia,
        db_column="id_materia",
        on_delete=models.CASCADE,
        related_name="temas_base",
    )
    nombre = models.CharField(max_length=200)
    detalle = models.TextField(blank=True, null=True)
    orden = models.IntegerField(default=1)

    class Meta:
        db_table = '"academico"."materia_tema"'
        unique_together = (("materia", "nombre"),)
        ordering = ["materia", "orden", "nombre"]
        permissions = (
            ("restrict_to_assigned_materiatema", "Ver y gestionar solo temas de materias asignadas"),
            ("copy_materiatema", "Copiar temario entre materias"),
        )

    def __str__(self):
        return f"{self.materia} - {self.nombre}"


class MateriaSubtema(models.Model):
    id = models.BigAutoField(primary_key=True)
    tema = models.ForeignKey(
        MateriaTema,
        db_column="id_materia_tema",
        on_delete=models.CASCADE,
        related_name="subtemas_base",
    )
    nombre = models.CharField(max_length=200)
    descripcion = models.TextField(blank=True, null=True)
    orden = models.IntegerField(default=1)

    class Meta:
        db_table = '"academico"."materia_subtema"'
        unique_together = (("tema", "nombre"),)
        ordering = ["tema", "orden", "nombre"]

    def __str__(self):
        return self.nombre


class Tema(models.Model):
    id = models.BigAutoField(primary_key=True)
    planificacion = models.ForeignKey(
        PlanificacionDocente,
        db_column="id_planificacion",
        on_delete=models.CASCADE,
        related_name="temas_planificacion",
    )
    materia_tema = models.ForeignKey(
        "academico.MateriaTema",
        db_column="id_materia_tema",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="temas_generados",
    )
    nombre = models.CharField(max_length=200)
    detalle = models.TextField(blank=True, null=True)
    orden = models.IntegerField(default=1)

    class Meta:
        db_table = '"academico"."tema"'
        ordering = ["planificacion", "orden", "nombre"]

    def __str__(self):
        return self.nombre


class Subtema(models.Model):
    id = models.BigAutoField(primary_key=True)
    tema = models.ForeignKey(
        "academico.Tema",
        db_column="id_tema",
        on_delete=models.CASCADE,
        related_name="subtemas_planificacion",
    )
    materia_subtema = models.ForeignKey(
        "academico.MateriaSubtema",
        db_column="id_materia_subtema",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="subtemas_generados",
    )
    nombre = models.CharField(max_length=200)
    descripcion = models.TextField(blank=True, null=True)
    orden = models.IntegerField(default=1)

    class Meta:
        db_table = '"academico"."subtema"'
        ordering = ["tema", "orden", "nombre"]

    def __str__(self):
        return self.nombre


class Competencia(models.Model):
    id = models.BigAutoField(primary_key=True)
    nombre = models.CharField(max_length=200)
    descripcion = models.TextField(blank=True, null=True)
    materias = models.ManyToManyField(
        Materia,
        blank=True,
        related_name="competencias_catalogo",
    )

    class Meta:
        db_table = '"academico"."competencia"'
        ordering = ["nombre"]

    def __str__(self):
        return self.nombre


class PlanificacionCompetencia(models.Model):
    id = models.BigAutoField(primary_key=True)
    planificacion = models.ForeignKey(
        PlanificacionDocente,
        db_column="id_planificacion",
        on_delete=models.CASCADE,
        related_name="competencias_planificacion",
    )
    competencia = models.ForeignKey(
        Competencia,
        db_column="id_competencia",
        on_delete=models.RESTRICT,
        related_name="planificaciones_competencia",
    )

    class Meta:
        db_table = '"academico"."planificacion_competencia"'
        unique_together = (("planificacion", "competencia"),)
        ordering = ["planificacion", "competencia"]

    def __str__(self):
        return f"{self.planificacion} - {self.competencia}"


class ClasePlanificacion(models.Model):
    id = models.BigAutoField(primary_key=True)
    planificacion = models.ForeignKey(
        PlanificacionDocente,
        db_column="id_planificacion",
        on_delete=models.CASCADE,
        related_name="clases_planificacion",
    )
    numero = models.IntegerField()
    nombre = models.CharField(max_length=200, blank=True, null=True)
    descripcion = models.TextField(blank=True, null=True)
    orden = models.IntegerField(default=1)

    class Meta:
        db_table = '"academico"."clase_planificacion"'
        unique_together = (("planificacion", "numero"),)
        ordering = ["planificacion", "orden", "numero"]

    def __str__(self):
        return self.nombre or f"Clase {self.numero}"


class Estrategia(models.Model):
    id = models.BigAutoField(primary_key=True)
    nombre = models.CharField(max_length=200)
    descripcion = models.TextField(blank=True, null=True)
    materias = models.ManyToManyField(
        Materia,
        blank=True,
        related_name="estrategias_catalogo",
    )

    class Meta:
        db_table = '"academico"."estrategia"'
        ordering = ["nombre"]

    def __str__(self):
        return self.nombre


class ClaseEstrategia(models.Model):
    id = models.BigAutoField(primary_key=True)
    clase_planificacion = models.ForeignKey(
        ClasePlanificacion,
        db_column="id_clase_planificacion",
        on_delete=models.CASCADE,
        related_name="estrategias_clase",
    )
    estrategia = models.ForeignKey(
        Estrategia,
        db_column="id_estrategia",
        on_delete=models.RESTRICT,
        related_name="clases_estrategia",
    )
    orden = models.IntegerField(default=1)

    class Meta:
        db_table = '"academico"."clase_estrategia"'
        unique_together = (("clase_planificacion", "estrategia"),)
        ordering = ["clase_planificacion", "orden", "estrategia"]

    def __str__(self):
        return f"{self.clase_planificacion} - {self.estrategia}"


class Recurso(models.Model):
    id = models.BigAutoField(primary_key=True)
    nombre = models.CharField(max_length=200)
    descripcion = models.TextField(blank=True, null=True)
    materias = models.ManyToManyField(
        Materia,
        blank=True,
        related_name="recursos_catalogo",
    )

    class Meta:
        db_table = '"academico"."recurso"'
        ordering = ["nombre"]
        permissions = [("access_bolsa_recursos", "Puede acceder a la bolsa de recursos")]

    def __str__(self):
        return self.nombre


class PlanificacionRecurso(models.Model):
    id = models.BigAutoField(primary_key=True)
    planificacion = models.ForeignKey(
        PlanificacionDocente,
        db_column="id_planificacion",
        on_delete=models.CASCADE,
        related_name="recursos_planificacion",
    )
    recurso = models.ForeignKey(
        Recurso,
        db_column="id_recurso",
        on_delete=models.RESTRICT,
        related_name="planificaciones_recurso",
    )

    class Meta:
        db_table = '"academico"."planificacion_recurso"'
        unique_together = (("planificacion", "recurso"),)
        ordering = ["planificacion", "recurso"]

    def __str__(self):
        return f"{self.planificacion} - {self.recurso}"


class MoodleCurso(models.Model):
    materia_curso = models.OneToOneField(MateriaCurso, on_delete=models.CASCADE, related_name="aula_moodle")
    clave = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    sitio = models.URLField(blank=True)
    curso_id = models.PositiveBigIntegerField(null=True, blank=True)
    completo = models.BooleanField(default=False)

    class Meta:
        db_table = '\"academico\".\"moodle_curso\"'
        default_permissions = ()
        permissions = (
            ("crear_moodlecurso", "Crear curso en Moodle con docentes y alumnos"),
            ("sincronizar_todos_moodlecurso", "Sincronizar todos los cursos con Moodle"),
        )

    @property
    def url(self):
        return f"{self.sitio.rstrip('/')}/course/view.php?id={self.curso_id}" if self.curso_id else ""


class MoodleConfiguracion(models.Model):
    """Única conexión Moodle utilizada por el sistema."""

    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    base_url = models.CharField(
        "URL de Moodle",
        max_length=500,
        default="https://aula.solucionesintegrales.xyz",
    )
    token_cifrado = models.TextField(blank=True, editable=False)
    clave_inicial_cifrada = models.TextField(blank=True, editable=False)
    ultima_prueba = models.DateTimeField(null=True, blank=True)
    ultima_prueba_exitosa = models.BooleanField(null=True, blank=True)
    ultimo_resultado = models.CharField(max_length=500, blank=True)
    usuario_updated = models.ForeignKey(
        "auth.User",
        db_column="id_usuario_updated",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        editable=False,
    )
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = '"academico"."moodle_configuracion"'
        default_permissions = ()
        verbose_name = "configuración de Moodle"
        verbose_name_plural = "configuración de Moodle"

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    def __str__(self):
        return self.base_url


class MoodleCuenta(models.Model):
    persona = models.ForeignKey("core.Partner", on_delete=models.PROTECT, related_name="cuentas_moodle")
    sitio = models.URLField()
    clave = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    usuario = models.CharField(max_length=100)
    usuario_id = models.PositiveBigIntegerField(null=True, blank=True)
    clave_inicial_cifrada = models.TextField(blank=True)

    class Meta:
        db_table = '"academico"."moodle_cuenta"'
        default_permissions = ()
        permissions = (
            ("exportar_moodlecuenta", "Descargar Excel de accesos iniciales Moodle"),
            (
                "suspender_inactivos_moodlecuenta",
                "Puede suspender estudiantes inactivos en Moodle",
            ),
        )
        constraints = [
            models.UniqueConstraint(fields=["persona", "sitio"], name="moodle_cuenta_persona_sitio"),
            models.UniqueConstraint(fields=["usuario", "sitio"], name="moodle_cuenta_usuario_sitio"),
        ]


class MoodleMatricula(models.Model):
    curso = models.ForeignKey(MoodleCurso, on_delete=models.CASCADE, related_name="matriculas")
    cuenta = models.ForeignKey(MoodleCuenta, on_delete=models.PROTECT)
    rol = models.CharField(max_length=20)
    confirmada = models.BooleanField(default=False)

    class Meta:
        db_table = '"academico"."moodle_matricula"'
        default_permissions = ()
        constraints = [models.UniqueConstraint(fields=["curso", "cuenta"], name="moodle_matricula_curso_cuenta")]


class MoodleCalificacion(models.Model):
    matricula = models.ForeignKey(
        MoodleMatricula,
        on_delete=models.CASCADE,
        related_name="calificaciones",
    )
    item_id = models.PositiveBigIntegerField()
    nombre = models.CharField(max_length=500)
    tipo = models.CharField(max_length=30)
    modulo = models.CharField(max_length=100, blank=True)
    instancia_id = models.PositiveBigIntegerField(null=True, blank=True)
    modulo_curso_id = models.PositiveBigIntegerField(null=True, blank=True)
    categoria_id = models.PositiveBigIntegerField(null=True, blank=True)
    nota = models.DecimalField(max_digits=14, decimal_places=5, null=True, blank=True)
    nota_minima = models.DecimalField(max_digits=14, decimal_places=5, null=True, blank=True)
    nota_maxima = models.DecimalField(max_digits=14, decimal_places=5, null=True, blank=True)
    nota_formateada = models.CharField(max_length=100, blank=True)
    rango_formateado = models.CharField(max_length=100, blank=True)
    porcentaje_formateado = models.CharField(max_length=100, blank=True)
    retroalimentacion = models.TextField(blank=True)
    fecha_envio = models.DateTimeField(null=True, blank=True)
    fecha_calificacion = models.DateTimeField(null=True, blank=True)
    oculta = models.BooleanField(default=False)
    activa = models.BooleanField(default=True)
    sincronizada_en = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = '"academico"."moodle_calificacion"'
        default_permissions = ()
        permissions = (
            ("access_docente_calificaciones", "Puede acceder a las calificaciones docentes"),
            ("access_all_calificaciones", "Puede ver las calificaciones de todos los alumnos"),
        )
        ordering = ["matricula__curso__materia_curso__materia__nombre", "tipo", "nombre", "item_id"]
        constraints = [
            models.UniqueConstraint(
                fields=["matricula", "item_id"],
                name="moodle_calificacion_matricula_item",
            )
        ]

    def __str__(self):
        return f"{self.matricula.cuenta.persona} - {self.nombre}: {self.nota_formateada or '-'}"

    @property
    def rango_display(self):
        return unescape(self.rango_formateado)
