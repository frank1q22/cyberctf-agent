# CyberCTF Agent worker container

Build a local CTF worker image when you want to customize the toolchain:

```bash
docker build -t cyberagent-ctf-worker:latest .
```

Then set:

```bash
CYBERAGENT_WORKER_IMAGE=cyberagent-ctf-worker:latest
```
