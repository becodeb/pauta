import fcntl
import os
import tempfile
import threading
import unittest

from pauta.publisher import SchedulerThread


class FakePublisher:
    def __init__(self):
        self.ticked = threading.Event()

    def tick(self):
        self.ticked.set()


class SchedulerLockTests(unittest.TestCase):
    def test_waits_for_a_held_lock_and_starts_once_it_is_released(self):
        data = tempfile.mkdtemp()
        holder = open(os.path.join(data, "scheduler.lock"), "w")
        fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)  # the old container during a redeploy
        pub = FakePublisher()
        th = SchedulerThread(pub, data, interval=0.05)
        th.start()
        try:
            self.assertFalse(pub.ticked.wait(0.3))
            self.assertTrue(th.is_alive())
            holder.close()  # the old container exits
            self.assertTrue(pub.ticked.wait(2))
        finally:
            th.stop.set()
            th.join(2)

    def test_stop_while_waiting_ends_the_thread(self):
        data = tempfile.mkdtemp()
        holder = open(os.path.join(data, "scheduler.lock"), "w")
        fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
        pub = FakePublisher()
        th = SchedulerThread(pub, data, interval=0.05)
        th.start()
        th.stop.set()
        th.join(2)
        self.assertFalse(th.is_alive())
        self.assertFalse(pub.ticked.is_set())
        holder.close()


if __name__ == "__main__":
    unittest.main()
