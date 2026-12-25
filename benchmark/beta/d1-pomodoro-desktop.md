A desktop app called pomodoro, in Python with Tk, a focus timer.

The window shows the time left as MM:SS and buttons to start, pause and reset.
A work period is 25 minutes and a break 5; both can be changed in two fields
(whole minutes, 1 to 120; anything else shows a message in the window). When a
period ends the window says so and the next period is ready to start. A count
shows how many work periods were finished today. The timer logic is kept apart
from the window so it can be tested without waiting real minutes.

It starts with `python -m pomodoro`.
