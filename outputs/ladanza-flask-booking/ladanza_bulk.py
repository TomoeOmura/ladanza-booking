"""Calendar-backed slot editing for the La Danza staff desk."""
from copy import deepcopy
from datetime import date, datetime, time, timedelta
import secrets

from ladanza_staff import StaffError


def entry(settings, resource, day, label):
    return settings.get('admin_slots', {}).get(resource, {}).get(day.isoformat(), {}).get(label)


def put_slot(settings, resource, day, label, value):
    settings.setdefault('admin_slots', {}).setdefault(resource, {}).setdefault(day.isoformat(), {})[label] = value


def calendar_allowed(m, resource, day):
    if day in m.CLOSED_DATES:
        return False
    if resource == 'チャーター' and day != m.LUNCH_DAY and (day.weekday() != 3 or day.day > 7):
        return False
    return True


def bulk_plan(m, payload, settings):
    if not isinstance(payload, dict) or payload.get('instructor') not in m.PRIVATE_INSTRUCTORS:
        raise StaffError('先生を選んでください')
    resource = payload['instructor']
    try:
        first, last = date.fromisoformat(payload['from']), date.fromisoformat(payload['to'])
        if not 0 <= (last - first).days < 366:
            raise ValueError
        excluded = payload.get('excluded_dates', [])
        if not isinstance(excluded, list) or len(excluded) != len(set(excluded)):
            raise ValueError
        if any(not first <= date.fromisoformat(d) <= last for d in excluded):
            raise ValueError
        weekdays = payload['weekdays']
        if not isinstance(weekdays, dict) or set(weekdays) - set(map(str, range(7))):
            raise ValueError
        pattern = {}
        for weekday in map(str, range(7)):
            rows = weekdays.get(weekday, [])
            if not isinstance(rows, list) or len(rows) > len(m.TIME_SLOTS):
                raise ValueError
            labels = [r['time'] for r in rows]
            if len(labels) != len(set(labels)) or any(t not in m.TIME_SLOTS for t in labels):
                raise ValueError
            if any(type(r.get('capacity')) is not int or r['capacity'] != 1 for r in rows):
                raise ValueError
            pattern[weekday] = [{'time': t, 'capacity': 1} for t in sorted(labels)]
        if not any(pattern.values()):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise StaffError('期間は366日以内、開始時間は10:00〜21:30の30分単位、枠数は1名で指定してください')
    configuration = {'instructor': resource, 'from': first.isoformat(), 'to': last.isoformat(),
                     'excluded_dates': sorted(excluded), 'weekdays': pattern}
    changed = deepcopy(settings)
    dates, skipped_past, skipped_closed = [], 0, 0
    now = datetime.now(m.JST)
    for offset in range((last - first).days + 1):
        day = first + timedelta(days=offset)
        key = day.isoformat()
        if key in excluded:
            continue
        result = {'date': key, 'times': [], 'created': 0, 'existing': 0}
        for row in pattern[str(day.weekday())]:
            label = row['time']
            if datetime.combine(day, m.clock(label), m.JST) <= now:
                skipped_past += 1
                continue
            if not calendar_allowed(m, resource, day) or settings['date_overrides'].get(resource, {}).get(key) == []:
                skipped_closed += 1
                continue
            existing = entry(settings, resource, day, label)
            enabled = label in m.schedule_labels(day, settings, resource)
            if existing is None and not enabled:
                put_slot(changed, resource, day, label, {'enabled': True, 'duration': 30, 'capacity': 1})
                if label not in m.schedule_labels(day, changed, resource):
                    del changed['admin_slots'][resource][key][label]
                    skipped_closed += 1
                    continue
            result['times'].append(label)
            result['existing' if existing is not None or enabled else 'created'] += 1
        if result['times']:
            dates.append(result)
    if not dates:
        raise StaffError('登録できる予約枠がありません。過去の日時・休業日・受付停止の日・サロンと重なる時間を除いて選んでください')
    summary = {'dates': dates, 'days': len(dates), 'total': sum(len(d['times']) for d in dates),
               'created': sum(d['created'] for d in dates), 'existing': sum(d['existing'] for d in dates),
               'excluded_days': len(excluded), 'skipped_past': skipped_past, 'skipped_closed': skipped_closed,
               'revision': m.settings_revision(settings)}
    return configuration, changed, summary


def apply_bulk(m, payload):
    settings = m.get_settings(force=True)
    if not isinstance(payload, dict) or payload.get('revision') != m.settings_revision(settings):
        raise StaffError('予約枠の設定が更新されています。「設定を直す」から内容を確認し直してください', 409)
    configuration, changed, result = bulk_plan(m, payload, settings)
    history = list(changed.get('bulk_history', []))
    history.insert(0, {'id': secrets.token_hex(12), 'configuration': configuration,
                      'total': result['total'], 'created_at': datetime.now(m.JST).isoformat()})
    counts, kept = {}, []
    for item in history:
        name = item['configuration']['instructor']
        counts[name] = counts.get(name, 0) + 1
        if counts[name] <= 10:
            kept.append(item)
    changed['bulk_history'] = kept
    m.set_settings(changed)
    return result


def save_slots(m, payload):
    settings = m.get_settings(force=True)
    if not isinstance(payload, dict) or payload.get('revision') != m.settings_revision(settings):
        raise StaffError('予約枠の設定が更新されています。最新の情報に更新してからお試しください', 409)
    slots = payload.get('slots')
    if not isinstance(slots, list) or not 1 <= len(slots) <= 500:
        raise StaffError('1回の追加は1〜500枠で指定してください')
    changed, normalized, seen = deepcopy(settings), [], set()
    for value in slots:
        try:
            resource = value['resource']
            start = m.parse_start(value['starts_at'])
            duration, capacity = value['duration'], value['capacity']
            enabled = value['enabled']
            if (resource not in m.SCHEDULE_RESOURCES or start.strftime('%H:%M') not in m.TIME_SLOTS
                    or start.second or start.microsecond or type(enabled) is not bool
                    or type(duration) is not int or duration < 15 or duration > 240 or duration % 5
                    or type(capacity) is not int or not 1 <= capacity <= 100
                    or (resource in m.PRIVATE_INSTRUCTORS and (capacity != 1 or duration != 30))
                    or start + timedelta(minutes=duration) > datetime.combine(start.date(), m.clock(settings['close_time']), m.JST)
                    or not calendar_allowed(m, resource, start.date())):
                raise ValueError
            if enabled and start <= datetime.now(m.JST):
                raise ValueError
            key = (resource, start.isoformat())
            if key in seen:
                raise ValueError
            seen.add(key)
            fee, note = value.get('fee', ''), value.get('note', '')
            if any(not isinstance(t, str) or len(t) > 500 for t in [fee, note]):
                raise ValueError
            normalized.append((resource, start, {'enabled': enabled, 'duration': duration, 'capacity': capacity,
                                                'fee': fee, 'note': note}))
        except (KeyError, ValueError, TypeError, AttributeError):
            raise StaffError('予約枠の日時・時間・定員を確認してください。個人レッスンは30分・1名です')
    first = min(s for _, s, _ in normalized)
    last = max(s + timedelta(minutes=v['duration']) for _, s, v in normalized)
    if (last.date() - first.date()).days >= 366:
        raise StaffError('1回の追加は366日以内の期間で指定してください')
    events = m.list_calendar_events(m.calendar_for(m.GROUP_INSTRUCTOR), first, last)
    for resource, start, value in normalized:
        if resource in ('サロン', 'チャーター') and value['enabled']:
            if any(m.event_is_active(e) and m.event_instructor(e) in m.PRIVATE_INSTRUCTORS
                   and m.overlaps(start, start + timedelta(minutes=value['duration']), *m.event_window(e)) for e in events):
                raise StaffError('この時間には個人レッスンの予約があります。別の時間を選んでください', 409)
        members = [e for e in events if m.event_private(e).get('source') == 'ladanza-booking'
                   and m.event_is_active(e) and m.daily_event_summary(e)['resource'] == resource
                   and m.event_window(e)[0] == start]
        if sum(m.booking_people(e) for e in members) > value['capacity']:
            raise StaffError('予約人数より少ない定員には変更できません', 409)
        if resource not in m.PRIVATE_INSTRUCTORS and members and any(int((m.event_window(e)[1] - start).total_seconds() / 60) != value['duration'] for e in members):
            raise StaffError('予約済みの枠は時間を変更できません。受付停止・再開のみ操作してください', 409)
        put_slot(changed, resource, start.date(), start.strftime('%H:%M'), value)
    for resource, start, value in normalized:
        if value['enabled'] and not m.slot_window_enabled(start, value['duration'], changed, resource):
            raise StaffError('サロン・チャーターなどの予定と重なるため、この時間は受付できません', 409)
    m.set_settings(changed)
    return {'saved': len(normalized), 'revision': m.settings_revision(changed)}
