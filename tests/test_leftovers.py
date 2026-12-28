"""A window a test has finished with is never destroyed on a background thread, which crashed Qt."""

import gc
import threading
import weakref

from PySide6.QtCore import QCoreApplication

from napos.ui.controller import Controller


def test_a_dropped_window_is_not_collected_on_a_passcode_thread() -> None:
    assert QCoreApplication.instance() or QCoreApplication([])
    controller = Controller()
    freed_on: list[threading.Thread] = []
    weakref.finalize(controller, lambda: freed_on.append(threading.current_thread()))
    del controller

    def busy() -> None:
        # Far past every threshold the collector has, so an automatic collection would run here.
        made = [[number] for number in range(100 * gc.get_threshold()[0])]
        assert made

    thread = threading.Thread(target=busy)
    thread.start()
    thread.join()  # rule20-signal: the thread only builds a list, then exits; its error fails the test

    assert all(where is threading.main_thread() for where in freed_on)
