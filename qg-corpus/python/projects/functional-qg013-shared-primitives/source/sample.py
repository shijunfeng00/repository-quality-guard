class Resource:
    def _a(self, value):
        return value + 1

    def _b(self, value):
        return value + 1

    def _c(self, value):
        return value + 1

    def _d(self, value):
        return value + 1

    def _e(self, value):
        return value + 1

    def first(self, value):
        return self._a(value)+self._b(value)+self._c(value)+self._d(value)+self._e(value)

    def second(self, value):
        return self._a(value)+self._b(value)+self._c(value)+self._d(value)+self._e(value)

