# Phase 1 validation

## Root cause

`ansible/inventory.ini` was correct, but `demo.sh` ran `ansible-playbook` from
`ansible/playbooks/`, where Ansible does not load `ansible/ansible.cfg`. With no
inventory, `hosts: local` matched nothing and the command still exited 0.

## Actually run (sandbox, ansible-core 2.21.7, Python 3.12)

Real Ansible, with **stand-in** `kubectl` and `minikube` scripts (no cluster).

| Check | Result |
|---|---|
| Original project, run from `ansible/playbooks/` | Reproduced: "no hosts matched", exit 0 |
| `--syntax-check`, all three playbooks | Pass |
| `ansible local --list-hosts`, from `ansible/` and with `-i` from the root | `localhost` |
| Playbook run without an inventory | Fails with a message, exit 2 |
| First deploy, then repeat deploy | Repeat: `changed=0`, no apply or delete |
| Simulated 4 replicas and NodePort | Both kept |
| Migration Job: running / failed / forced re-run | Waited / recreated / recreated |
| Missing image, wrong context | Stop with a message |
| `prerequisites.yml`, `verify.yml` | Pass |
| `demo.sh` from the packaged ZIP (GUI, curl, Locust also stubbed) | Reached the end, all three playbooks executed |
| `demo.sh` run a second time | One change: web manifest applied once after the switch to NodePort |
| `bash -n` and `shellcheck demo.sh` | Pass |
| `k8s/`, app sources, Locust test, Compose, Dockerfile | Unchanged |

`demo.sh` changes into `ansible/` and runs each playbook with `-i inventory.ini`.

## Needs your Minikube environment (not run)

```bash
cd ansible
ansible local --list-hosts
ansible-playbook -i inventory.ini playbooks/prerequisites.yml
ansible-playbook -i inventory.ini playbooks/deploy.yml
ansible-playbook -i inventory.ini playbooks/deploy.yml   # expect changed=0
ansible-playbook -i inventory.ini playbooks/verify.yml
cd .. && ./demo.sh
```

Also unverified: real `kubectl diff` output (the repeat-deploy result depends on
it), image build, HPA scaling under load, Ansible 2.22 and Fedora 45.

## Not in the ZIP

`.env`, uploaded captures (`backend/instance/`), `frontend/dist/` and caches.
Keep your originals. `compose.yaml` still contains its existing local-development
database password; it was left unchanged.
