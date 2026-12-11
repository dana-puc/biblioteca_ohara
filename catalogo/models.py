from django.db import models


class Categoria(models.Model):
    id_categoria = models.AutoField(primary_key=True)
    nombre = models.CharField(max_length=100, unique=True)

    class Meta:
        db_table = "categoria"

    def __str__(self):
        return self.nombre


class Ejemplar(models.Model):
    id_ejemplar = models.AutoField(primary_key=True)
    codigo = models.CharField(max_length=50, unique=True)
    titulo_libro = models.CharField(max_length=200)
    autor = models.CharField(max_length=150, blank=True, default="")
    estado = models.CharField(max_length=30, default="Disponible")
    categorias = models.ManyToManyField(
        Categoria,
        through="CategoriaLibro",
        related_name="ejemplares",
        blank=True,
    )

    class Meta:
        db_table = "Ejemplar"

    def __str__(self):
        return f"{self.codigo} - {self.titulo_libro}"


class CategoriaLibro(models.Model):
    id_categoria_libro = models.AutoField(primary_key=True, db_column="id")
    ejemplar = models.ForeignKey(
        Ejemplar,
        on_delete=models.CASCADE,
        db_column="id_ejemplar",
    )
    categoria = models.ForeignKey(
        Categoria,
        on_delete=models.CASCADE,
        db_column="id_categoria",
    )

    class Meta:
        db_table = "categoria_libro"
        managed = False


class Alumno(models.Model):
    id_alumno = models.AutoField(primary_key=True)
    nombre = models.CharField(max_length=150)
    matricula = models.CharField(max_length=50, blank=True, default="")
    correo = models.CharField(max_length=150, blank=True, default="")

    class Meta:
        db_table = "Alumno"

    def __str__(self):
        return self.nombre


class Prestamo(models.Model):
    id_prestamo = models.AutoField(primary_key=True)
    id_alumno = models.ForeignKey(Alumno, on_delete=models.CASCADE, db_column="id_alumno")
    id_ejemplar = models.ForeignKey(Ejemplar, on_delete=models.CASCADE, db_column="id_ejemplar")
    fecha_prestamo = models.DateField()
    fecha_devolucion_estimada = models.DateField(null=True, blank=True)

    class Meta:
        db_table = "Prestamo"