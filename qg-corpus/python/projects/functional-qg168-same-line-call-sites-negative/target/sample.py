class Processor:
    def run(self, value):
        return self._normalize(value) + self._normalize(value)

    def _normalize(self, value):
        return self._coerce(value)

    def _coerce(self, value):
        return self._finish(value)

    def _finish(self, value):
        return value.strip()
