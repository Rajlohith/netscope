# Presenting the NetScope autoscaling demo

**Before the session (5 minutes, once)**

1. `minikube start` and `minikube addons enable metrics-server`.
2. `./demo.sh` once as a dry run. The first run may install the monitoring stack and takes a few minutes; later runs skip that.
3. Put the browser on a large screen; the three tabs open in this order: NetScope, Grafana, Demo Control Panel.

**During the session (about 8 minutes)**

1. Run `./demo.sh`. Wait for "Demo ready" and the three tabs.
2. *Grafana tab:* point out the panels: CPU per pod, HPA desired and current replicas, available pods. One pod, low CPU. It refreshes every 5 s and needs no login.
3. *Control Panel tab:* choose **Normal** (50 users, 5 per second, 2 minutes, up to 5 pods, 50% CPU target). Mention that the replica slider only sets the HPA *maximum*; the HPA decides the actual count.
4. Press **Start Demo**. Switch to Grafana: CPU climbs above the target, desired replicas step up, current and available follow as pods start. Switch back to show requests per second, totals and the status changing to Scaling Up.
5. When the load ends the status becomes **Scaling Down**. Kubernetes waits a 5-minute stabilisation window before removing pods, so this is a good moment for questions. (**Stop Load Test** ends the load early.)
6. The terminal prints the results and the script exits by itself once the HPA is back at one pod and the original HPA settings are restored.

**If something goes wrong**

- Errors appear in a red banner in the control panel. After a failed run, fix the cause and press **Start Demo** again.
- Ctrl+C in the terminal stops Locust, restores the HPA settings and closes everything.
- Use **Light** (20 users, 3 pods) for a shorter, gentler run; **Heavy** (150 users) shows the full scale to 5 pods quickly.
- No browser available: `NETSCOPE_DEMO_NO_BROWSER=1 ./demo.sh` prints the three URLs.
