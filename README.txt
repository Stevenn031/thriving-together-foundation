Thriving Together Foundation website

The contact form stores messages in PostgreSQL. Donations, volunteer
signups, and event registrations have tables in schema.sql for when
those forms are added.

Start the database:

    docker compose up -d

Start the site:

    python3 -m venv .venv
    .venv/bin/pip install -r requirements.txt
    .venv/bin/python app.py

Then open http://127.0.0.1:8080

Receipts are sent from the no-reply Gmail account. Copy .env.example
to .env and set SMTP_PASSWORD to that account's App Password. Replies
go to thrivingtogetherfoundation@gmail.com. The receipt is an HTML
email: a banner, the person's message, a reply button, and the
community links.

The local database is postgresql://ttf:ttf@127.0.0.1:5432/thriving_together
Override it with the DATABASE_URL environment variable on a hosted server.

index.html    - main page
css/style.css - styles; brand colours are the variables at the top (:root)
images/       - logo and photos
app.py        - serves the site and saves contact messages
schema.sql    - database tables
