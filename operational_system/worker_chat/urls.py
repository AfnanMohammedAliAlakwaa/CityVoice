from django.urls import path
from . import views

app_name = 'worker_chat'
urlpatterns = [
    path('', views.index, name='index'),
    path('api/rooms/', views.rooms, name='rooms'),
    path('api/<str:room>/messages/', views.messages, name='messages'),
    path('api/<str:room>/send/', views.send, name='send'),
    path('api/<str:room>/read/', views.mark_read, name='read'),
    path('api/<str:room>/image/<int:message_id>/', views.image, name='image'),
]
