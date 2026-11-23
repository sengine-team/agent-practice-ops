# agent-runs

Pauses agent runs that stop making progress. Work is grouped into runs with a
deadline, an agent cap and a stuck rule. Every pause writes a short report and
notifies the owner. Nothing is killed.

Pilot: not installed by default until the owner reviews the limits.
