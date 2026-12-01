# Try it in one command

The demo runs Engage on your computer with fictional people and data, so you can click around
without setting anything up. You need Docker with Docker Compose. Nothing else is installed. The
steps below were tested with Docker Compose **v5.6.0** (`docker compose version`). Older releases
were not tested. The stack relies on `up --wait` with one-shot services that exit, so check that
behaviour first if you use another release.

> **Demo mode, not for production.** The demo signs people in without a password, runs with
> `DJANGO_DEBUG=1`, and uses demo data. Never run it on a server that people outside your own
> machine can reach. Use [Docker Compose](docker-compose.md) for a real install.

## Run it

```bash
make demo
```

This is the same as `docker compose -f compose.demo.yml up --build --wait`. The first run builds
the image, which takes a few minutes. The three Engage services share one image name,
`engage:demo`, but Compose still starts a build for each of them, so the first run builds three
times. Later runs start in well under a minute.

Open **http://localhost:8000** and choose one of the people:

| Button | Signs in as | What to look at |
| --- | --- | --- |
| Try as a student | Ada Learner | Events, a full event with a waitlist, the club page, the involvement record with a badge |
| Try as an officer | Omar Officer | The robotics society, its events and check-in, and its updates |
| Try as staff | Sam Staffer | The campus reports, built from 35 days of seeded activity |

To follow the logs, run `docker compose -f compose.demo.yml logs -f`. If port 8000 is taken, start
with `ENGAGE_PORT=8080 make demo` and open port 8080.

## Reset

```bash
make demo-down
```

This is `docker compose -f compose.demo.yml down -v`. It stops the containers and deletes the demo
database, the uploaded images, and the generated keys. The next `make demo` starts from fresh data. The demo dates are set when the data is first created, so a reset also brings the upcoming events up to date.

## How it works

- **Sign-in.** Demo mode is on only when `ENGAGE_DEMO_MODE=1` and `DJANGO_DEBUG=1`. The settings
  refuse `ENGAGE_DEMO_MODE` without DEBUG, so a production install cannot turn it on. The demo
  sign-in accepts only the three seeded people. It answers only a `Host` of `localhost` from a
  loopback or private peer address. The Host check defends against DNS rebinding only, since a
  client sets its own Host header. The real boundary is the `127.0.0.1` port binding, so never
  expose the demo port to another machine.
- **Secrets.** Nothing secret is stored in the repository. On first start, a small container
  writes a Django secret key, an encryption key and the database passwords into Docker volumes.
  The database admin URL sits in a separate volume, which only PostgreSQL and the setup step
  mount. Engage and the background worker never see it. Restarts reuse all of them. `down -v`
  deletes them.
- **Network.** Engage listens on `127.0.0.1:8000` only. PostgreSQL has no published port.
- **Data.** The seed runs once, when the first staff account is missing. It creates fictional
  people with `example.edu` addresses, two clubs with bundled images, upcoming and past events,
  a weekly series, a waitlist, announcements, a badge and report rollups. The check-in PIN for the
  live "Autonomous Rover Showcase" is `482913`. The seed acts on the whole database, so it refuses
  to run on a database that already holds other accounts or clubs. Pass `--force` to override.
- **Background jobs.** The worker runs as it does in production, so reminders, badges and rollups
  keep working. Email is printed to the container log instead of sent.

The seed is `service/src/engage/demo/management/commands/engage_seed_showcase.py`. The sign-in is
in `service/src/engage/demo/views.py`.
