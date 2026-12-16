#!/bin/zsh -l

cd -- "${0:A:h}" || exit 1

port=8768
address="http://127.0.0.1:$port"
if page=$(/usr/bin/curl --silent --fail --max-time 2 "$address/") &&
    [[ "$page" == *'id="schedule-grid"'* && "$page" == *'id="time-budget-tab"'* ]]; then
    exec /usr/bin/open "$address/"
fi

exec python3 time_planner.py --port "$port"
