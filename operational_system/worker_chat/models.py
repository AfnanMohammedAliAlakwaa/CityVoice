from django.conf import settings
from django.db import models


class ChatMessage(models.Model):
    room = models.CharField(max_length=120)
    sender = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='worker_chat_messages')
    sender_name = models.CharField(max_length=200)
    team_name = models.CharField(max_length=512, blank=True)
    body = models.TextField(blank=True, max_length=2000)
    image = models.BinaryField(null=True, editable=False)
    image_mime = models.CharField(max_length=32, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=['room', 'id'], name='wc_room_msg_idx')]


class ChatRead(models.Model):
    reader = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='worker_chat_reads')
    room = models.CharField(max_length=120)
    last_id = models.PositiveBigIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['reader', 'room'], name='wc_unique_reader_room')]
