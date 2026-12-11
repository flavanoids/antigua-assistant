# Scheduled requests

Antigua has no scheduler of her own. To have her do something at set times,
a systemd timer on the primary asks her the request, exactly as if someone
had said it, through `server/scripts/antigua_say.sh`:

    server/scripts/antigua_say.sh "play some jazz"

(`<repo>` is this checkout's absolute path.) The request goes to `/pipeline_text` with `quiet: true`, so she runs the skill
(music still plays) but doesn't answer out loud. Any request she understands
works, including a household shortcut from `server/config/shortcuts.yaml`, so
the shortcut keeps its own settings (playlist, shuffle, `volume:`).

## Adding one

The schedules are household details, so they live only in
`/etc/systemd/system` on the primary, never in git. One pair of units per
start or stop; a stop is just another request ("stop the music").

`/etc/systemd/system/antigua-example-on.service`:

    [Unit]
    Description=Example: music on
    After=antigua-server.service

    [Service]
    Type=oneshot
    ExecStart=<repo>/server/scripts/antigua_say.sh "play some jazz"

`/etc/systemd/system/antigua-example-on.timer`:

    [Unit]
    Description=Example: music on (weekdays 09:00)

    [Timer]
    OnCalendar=Mon..Fri *-*-* 09:00:00
    Persistent=false

    [Install]
    WantedBy=timers.target

Then:

    systemctl daemon-reload
    systemctl enable --now antigua-example-on.timer
    systemctl list-timers 'antigua-*'                 # next run
    systemctl start antigua-example-on.service        # try it now
    journalctl -u antigua-example-on.service -n 5     # "asked: … -> <reply>"

`Persistent=false`: a time missed while the server was off is skipped, not
run late. `systemd-analyze calendar "Wed..Fri 07:00"` checks an expression.

## Limits

- Primary only. During a failover to the backup nothing fires; the backup
  has no copies of these timers.
- A stop request acts on the speaker as it is then: "stop the music" pauses
  whatever is playing there, including music someone started by hand.
- Pause or remove one with `systemctl disable --now <name>.timer`.
