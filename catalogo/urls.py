from django.urls import path
from . import views

urlpatterns = [
    path("", views.lista_catalogo, name="lista_catalogo"),
    path("login/", views.login_view, name="login"),
    path("registro/", views.registro_view, name="registro"),
    path("logout/", views.logout_view, name="logout"),
    path("ejemplar/insertar/", views.insertar_ejemplar, name="insertar_ejemplar"),
    path("ejemplar/editar/<int:pk>/", views.editar_ejemplar, name="editar_ejemplar"),
    path("ejemplar/eliminar/<int:pk>/", views.eliminar_ejemplar, name="eliminar_ejemplar"),
    path("prestar/<int:pk>/", views.prestar_ejemplar, name="prestar_ejemplar"),
    path("devolver/<int:pk>/", views.devolver_ejemplar, name="devolver_ejemplar"),
    path("usuarios/guardar/", views.guardar_usuario, name="guardar_usuario"),
    path("usuarios/<int:user_id>/penalizacion/", views.gestionar_penalizacion_usuario, name="gestionar_penalizacion_usuario"),
]