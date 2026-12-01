from unittest.mock import Mock

from gway_rfid.feedback import Feedback


def test_progress_bar_uses_real_block_count_and_bounded_lease():
    feedback = Feedback()
    feedback.show = Mock()
    feedback.progress('01020304', 0, 64)
    feedback.progress('01020304', 32, 64)
    feedback.progress('01020304', 64, 64)
    assert [call.args[1] for call in feedback.show.call_args_list] == [
        'READ [........]', 'READ [####....]', 'READ [########]']
    assert all(call.kwargs['seconds'] == 120 for call in feedback.show.call_args_list)
