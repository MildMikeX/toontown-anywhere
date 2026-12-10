# Testing a change on the dev server

The dev server is a second copy of the game that gets every merged change within a couple of minutes, a whole night before players do.
Testing there is how a bad change gets caught before 04:00 Central, when the live server updates. This page is for testers and for
contributors checking their own merged work.

## What dev is

- A separate server on the maintainer's home server, with **its own copy of accounts and toons**. Nothing you do there reaches the live
  game, and it can be reset or restarted at any time (it restarts itself about a minute after most merges).
- It runs exactly what is on the fork's `anywhere` branch plus the newest resource packs. Live gets the same code at 04:00 Central.
- The address is on the home network (`http://192.168.40.134:7381/play/`). If you are not on that network, ask the maintainer how to reach
  it; remote access is arranged person by person.

## What to test

1. **The thing that changed.** The pull request says what it touches and how it was tested. Try that first, then try to break it:
   do it twice, do it with a full inventory, do it as a brand-new toon, do it while a friend is in the same district.
2. **Reconnecting.** Lose the connection (turn airplane mode on for ten seconds, or switch apps on a phone) and come back. The game should
   reconnect by itself.
3. **A quick look around.** Walk through a playground and a street, open the shticker book, speak with a friend, ride an elevator. A change
   in one place breaks things in another often enough that this is worth the five minutes.
4. **On the device that matters.** An iPhone Safari bug is not an Android Chrome bug. Say which you used.

## Reporting what you find

Post it in the Discord bug forum, one post per problem. The more of this you can include, the faster it gets fixed:

- **What you did**, step by step, and **what you expected** compared with **what happened**.
- **Where:** dev or live, which district, which street or building.
- **Device and browser**, with versions if you know them (for example "iPad Air, iPadOS 26, Home Screen app").
- **A fuller log.** Open the game with `?log=1` added to the address (so `.../play/?log=1`) for that visit. It records more for the
  maintainer to read; it never records chat that passes the filter, passwords or screenshots.
- **A screenshot or short screen recording**, if it is something you can see.
- **Whether it happens every time** or only sometimes.

Do not put passwords, other players' personal details, or the contents of private chats in a report.

## If you merged something and it is wrong

Say so as soon as you see it. Live updates at 04:00 Central, so a problem found on dev before then can be stopped: the maintainer can put
the nightly update on hold (`HOLD`, restart only) and a fix or a revert of your merge gets merged. A revert is not a failure; it is how
this is meant to work.
