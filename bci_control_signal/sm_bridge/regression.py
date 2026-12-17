"""Separate discrete evidence from signed scalar channels in typed frames."""
from collections import deque
from math import isfinite


def validate_settings(settings):
    if settings.get('regression_filter', 'pass') not in ('pass', 'window', 'kalman'):
        raise ValueError('未知回归滤波方法')
    for key in ('regression_window_s', 'process_noise', 'measurement_noise'):
        value = settings.get(key, 1.)
        if not isinstance(value, (int, float)) or not isfinite(value) or value <= 0:
            raise ValueError(f'{key} must be finite and positive')
    for key in ('classification_fields', 'regression_fields'):
        fields = settings.get(key, [])
        if not isinstance(fields, list) or not all(isinstance(k,str) and k.strip() for k in fields):
            raise ValueError(f'{key} must be a list of field names')
    if set(settings.get('classification_fields', ())) & set(settings.get('regression_fields', ())):
        raise ValueError('字段不能同时属于分类和回归')


def split_fields(values, flags, settings):
    classes = set(settings.get('classification_fields', ()))
    axes = set(settings.get('regression_fields', ()))
    if classes & axes:
        raise ValueError('字段不能同时属于分类和回归：' + ', '.join(sorted(classes & axes)))
    discrete, continuous = {}, {}
    for (key, value), flag in zip(values.items(), flags, strict=True):
        if key in axes or (flag and key not in classes):
            continuous[key] = value
        elif 0 <= value <= 1:
            discrete[key] = value
        else:
            raise ValueError('分类输入不在 [0, 1]：' + key)
    return discrete, continuous


class ScalarFilter:
    def __init__(self):
        self.history = deque()
        self.last = None
        self.estimate = {}
        self.variance = 1.

    def update(self, values, now, settings, stale_after):
        mode = settings.get('regression_filter', 'pass')
        if self.last is None or not 0 <= now-self.last <= stale_after or self.estimate.keys() != values.keys():
            self.history.clear()
            self.estimate = values.copy()
            self.variance = 1.
            self.last = now
        if mode == 'window':
            self.history.append((now, values.copy()))
            while self.history[0][0] < now-settings.get('regression_window_s', .2):
                self.history.popleft()
            self.estimate = {k: sum(row[k] for _, row in self.history)/len(self.history) for k in values}
        elif mode == 'kalman':
            predicted = self.variance + (now-self.last)*settings.get('process_noise', .1)
            gain = predicted/(predicted + settings.get('measurement_noise', .05))
            self.variance = (1-gain)*predicted
            self.estimate = {k: self.estimate[k]+gain*(v-self.estimate[k]) for k,v in values.items()}
        elif mode == 'pass':
            self.estimate = values.copy()
        else:
            raise ValueError('未知回归处理：' + str(mode))
        self.last = now
        return self.estimate.copy()
