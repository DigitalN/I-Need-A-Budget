# A Docker edition, beside the apps

People with a home server can run I Need A Budget there and use it from any browser on their
network. `scripts/docker/server.py` stands in for `main.py`: it serves the same `index.html`, with
`scripts/docker/bridge.js` in place of pywebview's bridge, and passes its requests to the same
`BudgetService.dispatch()`. Everything it needs is in `scripts/docker/`; nothing in
`Application Files/` changes for it, so the Mac and Windows apps are exactly what they were.

The apps still open no port. Only the container does, and only its owner decides who can
reach it.

## Considered options

- The desktop app in a container, shown over VNC: a big image, and a poor copy of a window.
- `scripts/preview.py` in a container: it has no password, no Downloads watcher and no save on
  stopping, because it's for looking at made-up data.
- A Linux app: still out (ADR 0009). It would need its own build, updates and testing on many
  desktops. A container is the same everywhere.

## Consequences

- It won't start until `INAB_PASSWORD` is set, or `INAB_NO_PASSWORD=1` says something in front
  of it asks for one; then it answers only to addresses and the names in `INAB_HOSTS`, so another
  website can't point its own name at it. The password isn't encrypted on the way: it's for a home network or a
  VPN, or behind a proxy with HTTPS, never straight on the internet.
- Requests that change something are JSON or PUT, which a browser won't send for another
  website without this server's say-so, and it never gives it.
- One budget and one password: everyone who has it sees everything. A tab hears of
  changes made in another and draws itself again.
- The files a browser sends are kept a week in its data folder, as a CSV may wait to be set up.
- The budget folder has to be in `/data`: anything else in a container goes when it's updated.
- It doesn't update itself: a newer image does. `docker.yml` publishes one after each release.
- `scripts/docker/server.py` changes three lines of `index.html` as it serves it and checks that each is
  there, so a page that no longer has one fails `test_docker.py`, not somebody's budget.
- The budget folder and its backups are in the one volume, so deleting it deletes both: the README says
  how to copy a backup out.
- Bringing a budget over with an AI assistant doesn't work there: the folder it's done through is inside
  the container, out of the assistant's reach.
- A container may run for months, so it backs up a changed budget once a day, as well as when
  it's stopped.
