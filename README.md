# Personal Time Planner

Plan activities in **Schedule**, set up a recurring week in **Weekly template**, and track your targets in **Weekly goals**.

## Screenshots

**Weekly schedule** — arrange activities by day and time of day, then check them off as you go.

![Weekly schedule with sample activities arranged across seven days](docs/images/schedule.png)

**Weekly goals** — compare your progress with targets measured in time or sessions.

![Weekly goals showing time-based and session-based progress](docs/images/weekly-goals.png)

## Run

On macOS, double-click **Start Schedule.command** in Finder to open the planner on port 8768.

You can also run this from the Schedule folder:

```bash
python3 time_planner.py
```
Press `Ctrl+C` in the terminal to stop it.

If port 8765 is in use, run:

```bash
python3 time_planner.py --port 8766
```
