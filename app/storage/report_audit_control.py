"""Independent atomic control record; no permissions or scheduling decisions."""
from app.core import config
from app.storage.report_audit_jobs import JobStore


CONTROL_ID = 'c0' * 16


def _store():
    return JobStore(config.REPORT_AUDIT_CONTROL_DIR)


def read_control():
    store = _store()
    if not store.path(CONTROL_ID).exists():
        return None
    return store.read(CONTROL_ID)


def mutate_control(initial, update):
    store = _store()
    store.create(CONTROL_ID, initial)
    return store.mutate(CONTROL_ID, update)[0]
