# Live-chat bot check and upload limit

Two protections (ORISO-Helm#99): a bot check for the anonymous live chat and the
normal registration, and an upload limit. Both run entirely on
our own servers: no paid service, no third-party request, no cookie, and nothing
is stored about the visitor.

## Bot check (ALTCHA proof of work)

The browser of a live-chat visitor, or of someone who registers, solves a small
arithmetic task in the background before UserService creates their account,
conversation and Matrix room. One switch covers both.
People see no puzzle. UserService issues and checks the challenge itself, so no
extra deployment is needed.

It is off by default (`userService.altcha.enabled: false`). To switch it on:

1. Deploy the Frontend with ORISO-Frontend#3097 and the UserService with
   ORISO-UserService#2006. While the check is on, an older Frontend cannot
   register anyone (before #3097) or open a live chat (before #3087). Scripts
   that register accounts directly need a solution as well.
2. Wait at least a day after the Frontend deploy before switching the check on.
   Pages that were already open keep the old build until they are reloaded; with
   the check on, registering there only shows the general error. If someone
   reports that, ask them to reload the page and try again.
3. Create one Secret per environment through the environment's secret manager,
   with at least 32 random characters (for example `openssl rand -base64 32`).
   Never put the value into a values file.
4. Set the values and roll out:

   ```yaml
   userService:
     altcha:
       enabled: true
       existingSecret:
         name: live-chat-altcha
         key: hmac-key
   ```

5. Check: `GET /service/users/altcha/challenge` answers `200` with a challenge
   (`204` means the check is off), a live-chat link opens as before, and a
   test registration goes through.

UserService refuses to start when the check is on and the key is missing or
shorter than 32 characters. To change the key, update the Secret and restart
UserService; challenges handed out before that (valid for five minutes) are then
refused once and the browser fetches a new one.

`maxNumber` sets the work. Raise it when bots still get through; slow phones wait
longer then. If Redis is down, solutions are still checked, but one solution can
be used more than once until it expires.

To switch the check off again, set `enabled: false`. The Frontend needs no change.

## Upload limit

Synapse counts the files each Matrix user uploads and answers `429` with
`Retry-After` once there are more than `matrix.uploadRateLimit.filesPerMinute`
(default 20) within a minute. Every live-chat guest is their own Matrix user, so
the limit applies per conversation; counsellors have the same limit per account.

The counters live in the memory of the Synapse process and start at zero after a
restart. With several Synapse media workers each would count on its own.

Changing the values restarts Synapse (`Recreate`), so plan it like any other
Synapse change.
