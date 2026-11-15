"""Durable job selection, exclusive claims, retries and dead-owner recovery."""

from copy import deepcopy
import os

import pytest

from amika.memory.errors import MemoryError
from amika.memory.jobs import (
    RETRY_DELAYS_MS, claim_jobs, complete_jobs, eligible_jobs, fail_jobs, rebuild_job,
    recover_jobs, retry_jobs,
)


def state():
    return {'generation': 'generation', 'jobs': [
        {'id': 'job_' + str(index), 'type': 'extract', 'sourceIds': ['event_' + str(index)],
         'state': 'queued', 'attempt': 0, 'dueAt': 120_000, 'generation': 'generation'}
        for index in range(10)]}


def test_extract_delay_batch_bound_and_explicit_rebuild_priority():
    value = state()
    assert eligible_jobs(value, 119_999) == []
    assert len(eligible_jobs(value, 120_000)) == 8
    assert eligible_jobs(value, 120_000, writer_ready=False) == []
    rebuild = rebuild_job(value, 120_000)
    assert eligible_jobs(value, 120_000) == [rebuild]
    with pytest.raises(MemoryError):
        rebuild_job(value, 120_000)


def test_claim_and_completion_preserve_durable_attempt_ownership():
    value = state()
    selected = claim_jobs(value, eligible_jobs(value, 120_000), 120_000)
    assert all(job['state'] == 'running' and job['ownerPid'] == os.getpid() and job['attempt'] == 1 for job in selected)
    with pytest.raises(MemoryError):
        claim_jobs(value, selected, 120_000)
    complete_jobs(value, selected, 120_005)
    assert all(job['state'] == 'complete' and 'ownerPid' not in job for job in value['jobs'][:8])
    assert value['jobs'][8]['state'] == 'queued'


def test_transient_retry_schedule_then_explicit_retry_invalid_evidence():
    value = state()
    value['jobs'] = value['jobs'][:1]
    for attempt, delay in enumerate(RETRY_DELAYS_MS, 1):
        selected = claim_jobs(value, value['jobs'], 1000)
        fail_jobs(value, selected, 'NETWORK', 1000)
        assert value['jobs'][0]['state'] == 'retry' and value['jobs'][0]['attempt'] == attempt
        assert value['jobs'][0]['dueAt'] == 1000 + delay
    selected = claim_jobs(value, value['jobs'], 1000)
    fail_jobs(value, selected, 'NETWORK', 1000)
    assert value['jobs'][0]['state'] == 'failed'
    assert retry_jobs(value, ['job_0'], 2000) == ['job_0']
    selected = claim_jobs(value, value['jobs'], 2000)
    fail_jobs(value, selected, 'INVALID_EVIDENCE', 2000)
    assert value['jobs'][0]['state'] == 'failed'
    assert retry_jobs(value, (), 3000) == ['job_0']
    assert value['jobs'][0]['attempt'] == 0 and 'errorCode' not in value['jobs'][0]


def test_stale_failure_cannot_modify_reassigned_job_and_unknown_owner_survives():
    value = state()
    selected = claim_jobs(value, value['jobs'][:1], 0)
    value['generation'] = value['jobs'][0]['generation'] = 'successor'
    before = deepcopy(value)
    fail_jobs(value, selected, 'NETWORK', 1)
    assert value == before
    value['jobs'][0]['ownerPid'] = 77777
    assert recover_jobs(value, 2, lambda pid: False) == []
    def unknown(pid):
        raise OSError('private ownership detail')
    assert recover_jobs(value, 2, unknown) == []
    assert recover_jobs(value, 2, lambda pid: True) == ['job_0']
    assert value['jobs'][0]['state'] == 'queued'
