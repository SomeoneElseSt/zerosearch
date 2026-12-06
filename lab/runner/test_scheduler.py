"""Unit tests for the pure scheduler rules (no hub, sandbox or GPU needed).

    python3 -m unittest lab/runner/test_scheduler.py
"""

import unittest

import scheduler


class SlotTests(unittest.TestCase):
    def test_free_slots_never_negative(self):
        self.assertEqual(scheduler.free_slots(3, 1), 2)
        self.assertEqual(scheduler.free_slots(2, 5), 0)

    def test_researcher_id_is_zero_padded(self):
        self.assertEqual(scheduler.next_researcher_id("lab-abc123", 7),
                         "lab-abc123-r07")


class TaskPickTests(unittest.TestCase):
    def test_picks_first_open_unreserved(self):
        tasks = [
            {"id": "t1", "status": "claimed"},
            {"id": "t2", "status": "open"},
            {"id": "t3", "status": "open"},
        ]
        self.assertEqual(scheduler.pick_open_task(tasks, {"t2"})["id"], "t3")

    def test_none_when_nothing_is_free(self):
        tasks = [{"id": "t1", "status": "closed"}, {"id": "t2", "status": "open"}]
        self.assertIsNone(scheduler.pick_open_task(tasks, {"t2"}))

    def test_only_this_launch_owns_tasks(self):
        tasks = [
            {"id": "t1", "created_by": "lab-smoke"},
            {"id": "t2", "created_by": "lab-abc123-director"},
            {"id": "t3", "created_by": "lab-abc123-r01"},
            {"id": "t4", "created_by": "lab-other-director"},
        ]
        self.assertEqual([t["id"] for t in scheduler.owned_tasks(tasks, "lab-abc123")],
                         ["t2", "t3"])


class RetireTests(unittest.TestCase):
    def test_done_marker_is_a_word(self):
        self.assertTrue(scheduler.done_in("work finished. DONE"))
        self.assertFalse(scheduler.done_in("nothing was done here"))

    def test_done_wins(self):
        self.assertEqual(scheduler.retire_reason("DONE", "open", 0, 10, 100), "done")

    def test_closed_task(self):
        self.assertEqual(scheduler.retire_reason("", "closed", 0, 10, 100), "task closed")

    def test_timeout(self):
        self.assertEqual(scheduler.retire_reason("", "claimed", 0, 100, 100), "timeout")

    def test_keeps_working(self):
        self.assertIsNone(scheduler.retire_reason("more to do", "claimed", 0, 10, 100))


class BriefTests(unittest.TestCase):
    def test_task_and_parents(self):
        text = scheduler.task_brief(
            {"id": "t2", "title": "child", "brief": "do the child thing"},
            [{"id": "t1", "title": "parent", "brief": "the parent idea"}])
        self.assertIn("t2: child", text)
        self.assertIn("do the child thing", text)
        self.assertIn("t1: parent", text)
        self.assertIn("the parent idea", text)


if __name__ == "__main__":
    unittest.main()
