"""Deterministic durable memory-job selection, ownership and retry transitions."""

from copy import deepcopy
import os
import re
from uuid import uuid4


RETRY_DELAYS_MS = (60_000, 300_000, 1_200_000)
TRANSIENT_CODES = {'NETWORK', 'SERVER', 'RATE_LIMIT', 'TIMEOUT', 'MEMORY_STORAGE', 'LOCK_BUSY'}


def error_code(error):
    value = getattr(error, 'code', None)
    return value if type(value) is str and re.fullmatch(r'[A-Z][A-Z0-9_]{0,63}', value) else 'MEMORY_OPERATION_FAILED'


def eligible_jobs(state, now, *, writer_ready=True, embedding_ready=True):
    eligible = [deepcopy(job) for job in state['jobs']
        if job.get('state') in ('queued', 'retry') and job.get('dueAt', 0) <= now
        and job.get('generation') == state['generation']
        and (writer_ready if job.get('type') == 'extract' else embedding_ready)]
    if not eligible:
        return []
    first = next((job for job in eligible if job.get('type') == 'reindex'), eligible[0])
    return [job for job in eligible if job.get('type') == 'extract'][:8] if first['type'] == 'extract' else [first]


def claim_jobs(state, selected, now, *, owner_pid=None):
    ids = {job['id'] for job in selected}
    claimed = []
    for job in state['jobs']:
        if job['id'] not in ids:
            continue
        if job.get('state') not in ('queued', 'retry') or job.get('generation') != state['generation']:
            from .errors import MemoryError
            raise MemoryError('LOCK_BUSY', 409)
        job.update(state='running', ownerPid=os.getpid() if owner_pid is None else owner_pid,
                   attempt=job.get('attempt', 0) + 1, generation=state['generation'], startedAt=now)
        claimed.append(deepcopy(job))
    if len(claimed) != len(ids):
        from .errors import MemoryError
        raise MemoryError('MEMORY_STALE', 409)
    return claimed


def complete_jobs(state, selected, now):
    ids = {job['id'] for job in selected}
    for job in state['jobs']:
        if job['id'] in ids and job.get('generation') == state['generation']:
            job.update(state='complete', completedAt=now)
            job.pop('ownerPid', None)
            job.pop('errorCode', None)


def fail_jobs(state, selected, code, now, *, disposed=False):
    claimed = {job['id']: job for job in selected}
    for job in state['jobs']:
        original = claimed.get(job['id'])
        if (original is None or job.get('state') != 'running'
                or job.get('generation') != original.get('generation')):
            continue
        job.pop('ownerPid', None)
        job['errorCode'] = code
        if disposed or code in ('ABORTED', 'MEMORY_STALE'):
            job.update(state='queued', dueAt=now)
        elif code in TRANSIENT_CODES and job.get('attempt', 0) <= len(RETRY_DELAYS_MS):
            job.update(state='retry', dueAt=now + RETRY_DELAYS_MS[max(0, job['attempt'] - 1)])
        else:
            job['state'] = 'failed'


def retry_jobs(state, ids, now):
    selected = set(ids)
    changed = []
    for job in state['jobs']:
        if selected and job['id'] not in selected or job.get('state') not in ('failed', 'retry'):
            continue
        job.update(state='queued', attempt=0, dueAt=now, generation=state['generation'])
        job.pop('ownerPid', None)
        job.pop('errorCode', None)
        changed.append(job['id'])
    return changed


def rebuild_job(state, now):
    previous = next((job for job in state['jobs']
                     if job['type'] == 'reindex' and job['state'] in ('queued', 'running', 'retry')), None)
    if previous is not None:
        from .errors import MemoryError
        raise MemoryError('LOCK_BUSY', 409)
    job = {'id': 'job_' + uuid4().hex, 'type': 'reindex', 'sourceIds': [], 'state': 'queued',
           'attempt': 0, 'dueAt': now, 'createdAt': now, 'generation': state['generation']}
    state['jobs'].append(job)
    return deepcopy(job)


def recover_jobs(state, now, process_dead):
    """An exclusive worker lease is required before invoking this transition."""
    changed = []
    for job in state['jobs']:
        if job.get('state') != 'running':
            continue
        pid = job.get('ownerPid')
        if pid != os.getpid():
            try:
                if not process_dead(pid):
                    continue
            except Exception:
                continue  # Unknown/live ownership must survive recovery.
        job.update(state='queued', dueAt=now, generation=state['generation'])
        job.pop('ownerPid', None)
        changed.append(job['id'])
    return changed
