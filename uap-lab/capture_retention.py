"""Apply automatic capture preferences at the time the camera saw the frame."""
from bisect import bisect_right
from math import isfinite


def valid_epoch(value):
    return type(value) in (float, int) and isfinite(value) and value >= 0


class RetentionHistory:
    def __init__(self, settings):
        self.epochs = []
        self.enabled = []
        changes = settings.get('anomalous_retention_changes', [])
        if not isinstance(changes, list):
            return
        for change in changes:
            if not isinstance(change, dict):
                break
            epoch, enabled = change.get('epoch'), change.get('enabled')
            if (not valid_epoch(epoch) or type(enabled) is not bool
                    or (self.epochs and epoch < self.epochs[-1])):
                break
            self.epochs.append(epoch)
            self.enabled.append(enabled)
        else:
            if not self.enabled or self.enabled[-1] is settings.get('retain_anomalous_only'):
                return
        # A damaged timeline cannot authorize dropping a capture.
        self.epochs.clear()
        self.enabled.clear()

    def enabled_at(self, epoch):
        if not self.epochs or not valid_epoch(epoch):
            return False
        i = bisect_right(self.epochs, epoch) - 1
        return i >= 0 and self.enabled[i]


def record_change(settings, enabled, epoch):
    if enabled == (settings.get('retain_anomalous_only') is True):
        return
    history = RetentionHistory(settings)
    changes = [dict(epoch=t, enabled=v) for t, v in zip(history.epochs, history.enabled)]
    if changes and epoch < changes[-1]['epoch']:
        raise ValueError('Station clock precedes the last retention change.')
    changes.append(dict(epoch=epoch, enabled=enabled))
    settings['anomalous_retention_changes'] = changes


def capture_metrics(metrics, observations, anomalous_only):
    if not anomalous_only:
        return metrics
    selected = [obj['box'] for obj in observations if obj.get('suggested_label') == 'anomalous']
    return dict(metrics, anomalous_trigger_boxes=selected)
