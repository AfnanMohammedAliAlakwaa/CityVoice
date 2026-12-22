(() => {
    'use strict';
    const app = document.getElementById('cv-chat');
    if (!app) return;
    const $ = id => document.getElementById('cvc-' + id);
    const csrf = app.querySelector('[name=csrfmiddlewaretoken]').value;
    const endpoint = (key, action) => app.dataset.base + 'api/' + encodeURIComponent(key) + '/' + action + '/';
    let rooms = [], active = null, filter = 'all', epoch = 0, first = 0, last = 0, lastDate = '', readSent = 0;
    let busy = false, threadBusy = false, sending = false, marking = false, peerRead = 0, previewUrl = null;
    const element = (tag, cls, content) => {
        const node = document.createElement(tag);
        if (cls) node.className = cls;
        if (content !== undefined) node.textContent = content;
        return node;
    };
    const avatar = room => room.kind === 'coordination' ? '↔' : room.kind === 'team' ? '♟' : (room.title.trim()[0] || '؟');
    const selected = () => rooms.find(r => r.key === active);
    const status = msg => { $('status').textContent = msg; $('status').hidden = !msg; };
    async function json(url, opts = {}) {
        const resp = await fetch(url, {credentials: 'same-origin', cache: 'no-store', ...opts, headers: {'X-CSRFToken': csrf, ...(opts.headers || {})}});
        if (resp.redirected) { window.location.assign(resp.url); throw new Error('انتهت الجلسة.'); }
        let data;
        try { data = await resp.json(); } catch { throw new Error(resp.status === 404 ? 'المحادثة غير متاحة.' : 'تعذر الاتصال بالخادم.'); }
        if (!resp.ok) throw new Error(data.error || 'تعذر إتمام العملية.');
        return data;
    }
    function renderRooms() {
        const term = $('search').value.trim().toLowerCase();
        const list = $('rooms');
        const shown = rooms.filter(r => (filter === 'all' || (filter === 'groups' && r.kind !== 'direct') || (filter === 'direct' && r.kind === 'direct')) && (r.title + ' ' + r.subtitle).toLowerCase().includes(term));
        const total = rooms.reduce((sum, r) => sum + r.unread, 0);
        $('total').hidden = !total;
        $('total').textContent = total ? total + ' غير مقروءة' : '';
        list.replaceChildren();
        if (!shown.length) { list.append(element('p', 'cvc-note', rooms.length ? 'لا توجد نتائج مطابقة.' : 'لا توجد محادثات. يجب أن تكون عضوًا في فريق صيانة نشط.')); return; }
        for (const room of shown) {
            const row = element('button', 'cvc-room' + (room.key === active ? ' chosen' : ''));
            row.type = 'button';
            row.setAttribute('aria-pressed', String(room.key === active));
            const icon = element('span', 'cvc-avatar', avatar(room)); icon.dataset.kind = room.kind;
            const label = element('span', 'cvc-room-label');
            label.append(element('strong', '', room.title), element('small', '', room.last || room.subtitle));
            const meta = element('span', 'cvc-room-meta');
            if (room.time) meta.append(element('span', '', room.time));
            if (room.unread) meta.append(element('span', 'cvc-count', room.unread));
            row.append(icon, label, meta); row.addEventListener('click', () => openRoom(room)); list.append(row);
        }
    }
    function clearPhoto() {
        if (previewUrl) URL.revokeObjectURL(previewUrl);
        previewUrl = null; $('photo').value = ''; $('preview-image').removeAttribute('src'); $('preview').hidden = true;
    }
    function clearDraft() { $('body').value = ''; clearPhoto(); }
    function closeRoom() {
        epoch++; active = null; first = last = readSent = peerRead = 0; lastDate = ''; threadBusy = false;
        clearDraft(); $('messages').replaceChildren(); $('active').hidden = true; $('placeholder').hidden = false; app.classList.remove('open'); status(''); renderRooms();
    }
    async function refreshRooms() {
        const data = await json(app.dataset.rooms);
        rooms = data.rooms;
        if (active && !selected()) closeRoom();
        renderRooms();
    }
    function nearBottom() { const s = $('scroll'); return s.scrollHeight - s.scrollTop - s.clientHeight < 85; }
    function bottom() { $('scroll').scrollTop = $('scroll').scrollHeight; }
    function dayLabel(date) { return element('div', 'cvc-day', date); }
    function bubble(m) {
        const row = element('div', 'cvc-msg' + (m.own ? ' own' : ''));
        const b = element('div', 'cvc-bubble');
        if (!m.own) {
            const author = element('div', 'cvc-author', m.sender);
            if (selected()?.kind === 'coordination' && m.team) author.append(element('span', 'cvc-team', m.team));
            b.append(author);
        }
        if (m.image) {
            const a = element('a'); a.href = m.image; a.target = '_blank'; a.rel = 'noopener noreferrer';
            const img = element('img','cvc-image'); img.src = m.image; img.alt = 'صورة مرفقة بالرسالة'; img.loading = 'lazy';
            img.addEventListener('load', () => { if (nearBottom()) bottom(); }); a.append(img); b.append(a);
        }
        if (m.body) b.append(element('p', 'cvc-text', m.body));
        const meta = element('div', 'cvc-meta', m.time);
        if (m.own) {
            const tick = element('span','cvc-tick','✓'); tick.dataset.mid = String(m.id); meta.append(tick);
        }
        b.append(meta); row.append(b); return row;
    }
    function ticks() {
        const direct = selected()?.kind === 'direct';
        $('messages').querySelectorAll('.cvc-tick').forEach(t => {
            const seen = direct && Number(t.dataset.mid) <= peerRead;
            t.textContent = seen ? '✓✓' : '✓'; t.classList.toggle('read', seen);
            t.title = seen ? 'قرأها المستلم' : 'تم الإرسال';
        });
    }
    function appendMessages(messages) {
        const frag = document.createDocumentFragment();
        for (const m of messages) {
            if (m.id <= last) continue;
            if (m.date !== lastDate) frag.append(dayLabel(m.date));
            frag.append(bubble(m)); lastDate = m.date; first = first || m.id; last = m.id;
        }
        $('messages').append(frag); $('empty').hidden = Boolean(last); ticks();
    }
    async function readVisible() {
        if (!active || !last || last <= readSent || document.hidden || !nearBottom() || marking || (window.matchMedia('(max-width:760px)').matches && !app.classList.contains('open'))) return;
        const key = active, generation = epoch, cursor = last;
        marking = true;
        try {
            const data = new FormData(); data.append('last_id', String(cursor));
            await json(endpoint(key,'read'), {method:'POST', body:data});
            if (epoch === generation) readSent = cursor;
        } catch { /* A later poll retries. */ }
        finally { marking = false; }
    }
    async function loadMessages(initial = false) {
        if (!active || threadBusy) return;
        const key = active, generation = epoch, wasBottom = nearBottom(); threadBusy = true;
        try {
            const query = initial || !last ? '' : '?after=' + last;
            const data = await json(endpoint(key, 'messages') + query);
            if (generation !== epoch) return;
            peerRead = data.peer_read;
            appendMessages(data.messages);
            if (initial || !query) $('older').hidden = !data.more;
            if (initial || wasBottom) bottom();
            if (!data.pending) await readVisible();
            status('');
        } catch (err) { if (generation === epoch) status(err.message); }
        finally { if (generation === epoch) threadBusy = false; }
    }
    async function openRoom(room) {
        if (active === room.key) { app.classList.add('open'); return; }
        if (sending) return;
        if (($('body').value.trim() || $('photo').files.length) && !window.confirm('لديك رسالة غير مرسلة. الانتقال إلى محادثة أخرى؟')) return;
        epoch++; active = room.key; first = last = readSent = peerRead = 0; lastDate = ''; threadBusy = false; clearDraft();
        $('messages').replaceChildren(); $('empty').hidden = true; $('older').hidden = true; $('name').textContent = room.title; $('subtitle').textContent = room.subtitle;
        $('avatar').textContent = avatar(room); $('avatar').dataset.kind = room.kind;
        $('placeholder').hidden = true; $('active').hidden = false; app.classList.add('open'); status(''); renderRooms();
        await loadMessages(true);
    }
    $('older').addEventListener('click', async () => {
        if (!active || !first || threadBusy) return;
        const key = active, generation = epoch, before = first, s = $('scroll'), oldHeight = s.scrollHeight;
        threadBusy = true;
        try {
            const data = await json(endpoint(key,'messages') + '?before=' + before);
            if (generation !== epoch) return;
            const frag = document.createDocumentFragment(); let date = '';
            for (const m of data.messages) {
                if (m.id >= before) continue;
                if (date !== m.date) frag.append(dayLabel(m.date));
                frag.append(bubble(m)); date = m.date;
            }
            if (date && $('messages').firstElementChild?.classList.contains('cvc-day') && $('messages').firstElementChild.textContent === date) $('messages').firstElementChild.remove();
            $('messages').prepend(frag);
            if (data.messages.length) first = data.messages[0].id;
            $('older').hidden = !data.more; peerRead = data.peer_read; ticks(); s.scrollTop += s.scrollHeight - oldHeight;
        } catch (err) { if (generation === epoch) status(err.message); }
        finally { if (generation === epoch) threadBusy = false; }
    });
    $('back').addEventListener('click', () => { app.classList.remove('open'); });
    $('search').addEventListener('input', renderRooms);
    app.querySelectorAll('[data-filter]').forEach(btn => btn.addEventListener('click', () => {
        filter = btn.dataset.filter; app.querySelectorAll('[data-filter]').forEach(b => b.classList.toggle('selected', b === btn)); renderRooms();
    }));
    $('photo').addEventListener('change', () => {
        if (previewUrl) URL.revokeObjectURL(previewUrl);
        previewUrl = null;
        const file = $('photo').files[0];
        if (!file) { clearPhoto(); return; }
        if (file.size > 4*1024*1024 || !['image/jpeg','image/png','image/webp'].includes(file.type)) { clearPhoto(); status('اختر صورة JPG أو PNG أو WebP، حتى 4 ميجابايت.'); return; }
        previewUrl = URL.createObjectURL(file); $('preview-image').src = previewUrl; $('filename').textContent = file.name; $('preview').hidden = false; status('');
    });
    $('remove').addEventListener('click', clearPhoto);
    $('scroll').addEventListener('scroll', readVisible, {passive:true});
    $('form').addEventListener('submit', async e => {
        e.preventDefault(); if (!active || sending) return;
        const body = $('body').value.trim(); if (!body && !$('photo').files.length) { status('اكتب رسالة أو أرفق صورة.'); return; }
        const key = active, generation = epoch;
        sending = true; $('send').disabled = true; status('جارٍ الإرسال…');
        try {
            const data = new FormData($('form')); data.set('body', body);
            await json(endpoint(key,'send'), {method:'POST',body:data});
            if (generation === epoch) { clearDraft(); bottom(); await loadMessages(false); bottom(); status(''); }
        } catch (err) { if (generation === epoch) status(err.message); }
        finally { sending = false; $('send').disabled = false; }
        poll();
    });
    async function poll() {
        if (busy || document.hidden) return;
        busy = true;
        try { await refreshRooms(); if (active) await loadMessages(false); }
        catch (err) { if (active) status(err.message); else $('rooms').replaceChildren(element('p','cvc-note',err.message)); }
        finally { busy = false; }
    }
    document.addEventListener('visibilitychange', () => { if (!document.hidden) poll(); });
    poll(); window.setInterval(poll, 3500);
})();
