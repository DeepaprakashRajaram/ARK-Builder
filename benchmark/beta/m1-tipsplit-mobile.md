A mobile app called tipsplit, in Python, that a group uses at a restaurant
table to split a bill on one phone. It installs to the home screen and works
offline after the first visit; its small server uses only the standard library.

The user enters the bill total, picks a tip of 10, 15 or 20 percent (or types
one), and the number of people. The app shows the tip, the total and each
person's share, rounded up to the cent so the shares cover the total. Totals
must be above zero and people from 1 to 50; anything else shows a message next
to the field. The last ten splits are kept on the phone and listed under the
form.

It starts with `python -m tipsplit` and listens on 127.0.0.1 port 8000.
