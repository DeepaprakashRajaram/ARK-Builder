A web app called shelf, in TypeScript, for keeping a reading list in the
browser, served by its own small server with only Node's standard library.

The page lists books, each with a title, an author and a status (to read,
reading, done). A form adds a book; the title and the author are required, and
the page says which field is missing without reloading. Each book has buttons
to change its status and to remove it. A filter shows all books or one status.
The list is kept by the server in memory while it runs. The page works with the
keyboard alone and has no accessibility problems.

It starts with `npm start` and listens on 127.0.0.1 port 3000.
