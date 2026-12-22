from io import BytesIO
from PIL import Image, ImageOps, UnidentifiedImageError
from django.db import transaction
from django.http import HttpResponse, JsonResponse, Http404
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST
from field_worker_portal.decorators import field_worker_required
from maintenance.models import MaintenanceTeamMember
from .models import ChatMessage, ChatRead


def display_name(user):
    return (user.get_full_name().strip() or user.get_username())[:200]


def allowed_rooms(user):
    valid = MaintenanceTeamMember.objects.filter(team__is_active=True, worker__is_active=True, worker__role='field_worker', worker__is_superuser=False)
    mine = list(valid.filter(worker=user).select_related('team').order_by('team__name', 'team_id'))
    result = {}
    if not mine:
        return result
    team_names = '، '.join(m.team.name for m in mine)[:512]
    coord_since = min(m.joined_at for m in mine)
    result['coordination'] = dict(title='التنسيق بين الفرق', kind='coordination', subtitle='جميع فرق الصيانة النشطة', since=coord_since, team_name=team_names)
    peers = valid.filter(team_id__in=[m.team_id for m in mine]).exclude(worker=user).select_related('team', 'worker').order_by('worker__first_name', 'worker__username')
    for member in mine:
        result[f'team-{member.team_id}'] = dict(title=member.team.name, kind='team', subtitle='مجموعة الفريق', since=member.joined_at, team_name=member.team.name)
    memberships = {m.team_id: m for m in mine}
    for peer in peers:
        first, second = sorted((user.pk, peer.worker_id))
        key = f'direct-{peer.team_id}-{first}-{second}'
        member = memberships[peer.team_id]
        result[key] = dict(title=display_name(peer.worker), kind='direct', subtitle=member.team.name, since=max(member.joined_at, peer.joined_at), team_name=member.team.name, peer_id=peer.worker_id)
    return result


def get_room(user, key):
    room = allowed_rooms(user).get(key)
    if room is None:
        raise Http404
    return room


def visible(key, room):
    return ChatMessage.objects.filter(room=key, created_at__gte=room['since'])


def lightweight(qs):
    return qs.defer('image')


def serialize(message, user, room):
    return dict(id=message.pk, own=message.sender_id == user.pk, sender=message.sender_name, team=message.team_name, body=message.body, time=timezone.localtime(message.created_at).strftime('%H:%M'), date=timezone.localtime(message.created_at).strftime('%Y/%m/%d'), image=reverse('worker_chat:image', args=[message.room, message.pk]) if message.image_mime else '')


def integer(value):
    try:
        return max(0, min(int(value), 9223372036854775807))
    except (TypeError, ValueError):
        return 0


@field_worker_required
@never_cache
@require_GET
def index(request):
    return render(request, 'worker_chat/index.html')


@field_worker_required
@never_cache
@require_GET
def rooms(request):
    allowed = allowed_rooms(request.user)
    reads = dict(ChatRead.objects.filter(reader=request.user, room__in=allowed).values_list('room', 'last_id'))
    output = []
    for key, room in allowed.items():
        qs = visible(key, room)
        last = qs.order_by('-id').values('id', 'body', 'image_mime', 'created_at').first()
        unread = qs.filter(id__gt=reads.get(key, 0)).exclude(sender=request.user).count()
        output.append(dict(key=key, title=room['title'], subtitle=room['subtitle'], kind=room['kind'], last=(last['body'][:100] or 'صورة') if last else '', time=timezone.localtime(last['created_at']).strftime('%H:%M') if last else '', last_id=last['id'] if last else 0, unread=unread))
    output.sort(key=lambda r: (r['kind'] == 'coordination', r['last_id'], r['kind'] == 'team'), reverse=True)
    return JsonResponse({'rooms': output})


@field_worker_required
@never_cache
@require_GET
def messages(request, room):
    meta = get_room(request.user, room)
    qs = lightweight(visible(room, meta))
    after = integer(request.GET.get('after'))
    before = integer(request.GET.get('before'))
    if after:
        rows = list(qs.filter(id__gt=after).order_by('id')[:51])
        more = False
        pending = len(rows) > 50
        rows = rows[:50]
    else:
        if before:
            qs = qs.filter(id__lt=before)
        rows = list(qs.order_by('-id')[:51])
        more = len(rows) > 50
        rows = list(reversed(rows[:50]))
        pending = False
    peer_read = 0
    if meta.get('peer_id'):
        peer_read = ChatRead.objects.filter(reader_id=meta['peer_id'], room=room).values_list('last_id', flat=True).first() or 0
    return JsonResponse({'messages': [serialize(m, request.user, meta) for m in rows], 'more': more, 'pending': pending, 'peer_read': peer_read})


def safe_image(upload):
    if upload.size > 4 * 1024 * 1024:
        raise ValueError('حجم الصورة يتجاوز 4 ميجابايت.')
    try:
        with Image.open(upload) as im:
            if im.format not in {'JPEG', 'PNG', 'WEBP'} or im.width * im.height > 16000000:
                raise ValueError('استخدم صورة JPG أو PNG أو WebP بحجم مناسب.')
            im = ImageOps.exif_transpose(im).convert('RGB')
            im.thumbnail((1600, 1600))
            buf = BytesIO()
            im.save(buf, 'WEBP', quality=82)
            return buf.getvalue()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ValueError('تعذر قراءة الصورة.') from exc


@field_worker_required
@never_cache
@require_POST
def send(request, room):
    meta = get_room(request.user, room)
    body = request.POST.get('body', '').strip()
    upload = request.FILES.get('photo')
    if len(body) > 2000 or (not body and not upload):
        return JsonResponse({'error': 'أدخل رسالة أو صورة (2000 حرف كحد أقصى).'}, status=400)
    photo = None
    if upload:
        try:
            photo = safe_image(upload)
        except ValueError as exc:
            return JsonResponse({'error': str(exc)}, status=400)
    message = ChatMessage.objects.create(room=room, sender=request.user, sender_name=display_name(request.user), team_name=meta['team_name'], body=body, image=photo, image_mime='image/webp' if photo is not None else '')
    return JsonResponse({'id': message.pk}, status=201)


@field_worker_required
@never_cache
@require_POST
def mark_read(request, room):
    meta = get_room(request.user, room)
    cursor = integer(request.POST.get('last_id'))
    if not cursor or not visible(room, meta).filter(pk=cursor).exists():
        return JsonResponse({'error': 'رسالة غير موجودة.'}, status=400)
    with transaction.atomic():
        receipt, _ = ChatRead.objects.get_or_create(reader=request.user, room=room)
        ChatRead.objects.filter(pk=receipt.pk, last_id__lt=cursor).update(last_id=cursor)
    return JsonResponse({'ok': True})


@field_worker_required
@never_cache
@require_GET
def image(request, room, message_id):
    meta = get_room(request.user, room)
    message = visible(room, meta).filter(pk=message_id, image_mime='image/webp').only('image').first()
    if not message or message.image is None:
        raise Http404
    response = HttpResponse(bytes(message.image), content_type='image/webp')
    response['X-Content-Type-Options'] = 'nosniff'
    response['Content-Disposition'] = 'inline; filename="chat.webp"'
    response['Cache-Control'] = 'private, no-store'
    return response
