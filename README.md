# Learning Agent

A teacher agent for a self-taught curriculum. Every morning it sends a Claude push notification with the day's lesson, publishes a Today page with the material, and records the reply. Sundays are seminars.

- Design: [SPEC.md](SPEC.md)
- How the morning session works: [agent/MORNING.md](agent/MORNING.md)
- The plan: [curricula/philosophy.yaml](curricula/philosophy.yaml)

```bash
python3 tools/la.py today            # what's due today
python3 tools/la.py status           # where you are in the plan
python3 tools/la.py render           # build/today.html
python3 -m pytest -q                 # tests
```

## Talking to the agent

Everything happens in the one Claude session called **Learning agent**. Plain language works; these are the things it understands without asking back:

- Your 3–5 sentence note (marks the day done) · `done` · `skip` · `not today`
- `yes` / `no` when it asks whether you did yesterday's lesson
- `too hard`, `too easy`, `too long` (feedback for Sunday, nothing changes today)
- A pasted reconstruction (saved to the unit folder; marks the write day done)
- A question about the reading
- `status` · `link` · `show the week` · `show my notes`
- `pause until <date>` · `resume` · `change the time to 5am` · `I'm in London this week`
- `catch up` on a Sunday with no reconstruction · `do the seminar now` · `give me tomorrow's too`
- `nudge me at 8pm if I haven't replied`

Page design changes and new features go to the builder session, not the agent.
