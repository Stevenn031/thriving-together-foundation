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

Each saved message is emailed to thrivingtogetherfoundation@gmail.com
from the no-reply Gmail account. Reply to that copy to write back to
the person. They also get a receipt, and replies to the receipt come
to the foundation inbox. Copy .env.example to .env and set
SMTP_PASSWORD to the no-reply account's App Password. The receipt is
an HTML letter: a header, the person's message, ways to take part,
and the Co-operative Bank paybill 400200, account 42248.
Messages are kept for 12 months, then deleted. The contact form
asks the person to read the privacy notice before it will save.

The local database is postgresql://ttf:ttf@127.0.0.1:5432/thriving_together
Override it with the DATABASE_URL environment variable on a hosted server.

index.html    - main page
css/style.css - styles; brand colours are the variables at the top (:root)
images/       - logo and photos
app.py        - serves the site and saves contact messages
schema.sql    - database tables
