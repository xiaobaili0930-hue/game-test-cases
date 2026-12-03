import queue
import unittest
from unittest.mock import patch
import bot

class FloatingControls(unittest.TestCase):
    def setUp(self):
        bot.GUI_COMMANDS = queue.Queue()
        bot.GUI_STATUS = queue.Queue()
        bot.GUI_STOP.clear()

    def tearDown(self):
        bot.GUI_COMMANDS = None
        bot.GUI_STATUS = None
        bot.GUI_STOP.clear()

    def test_pause_resume_events_reach_existing_control_loop(self):
        bot.GUI_COMMANDS.put('p')
        bot.GUI_COMMANDS.put('r')
        with patch('builtins.print'):
            self.assertTrue(bot.wait_with_controls())
        self.assertEqual(bot.GUI_STATUS.get_nowait(), '已暂停')
        self.assertEqual(bot.GUI_STATUS.get_nowait(), '运行中')
        self.assertTrue(bot.GUI_COMMANDS.empty())

    def test_exit_prevents_next_action(self):
        bot.GUI_STOP.set()
        with self.assertRaises(KeyboardInterrupt):
            bot.wait_with_controls()

    def test_unknown_page_resume_can_use_button_queue(self):
        bot.GUI_COMMANDS.put('r')
        with patch('builtins.print'):
            bot.wait_for_resume()
        self.assertEqual(bot.GUI_STATUS.get_nowait(), '已暂停')
        self.assertEqual(bot.GUI_STATUS.get_nowait(), '运行中')

if __name__ == '__main__':
    unittest.main()
