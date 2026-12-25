A small web app called todo, in Python, using only the standard library on
the server and plain HTML, CSS and JavaScript in the browser.

The page at `/` shows a heading "To do", a text field labelled "New task", an
"Add" button and the list of tasks. With no tasks, the list area says
"Nothing to do". Typing a task and pressing Add (or Enter) adds it to the end
of the list and clears the field; an empty or blank task is not added. Each
task has a checkbox to mark it done (a done task is shown struck through) and
a "Delete" button that removes it. The tasks are kept on the server in memory,
through a small JSON API the page calls, so reloading the page keeps them.

It starts with `python -m todo` and listens on 127.0.0.1 port 8000 unless
`--port` gives another.
