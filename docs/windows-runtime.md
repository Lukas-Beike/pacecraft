# Local Windows runtime

The athlete's Windows machine runs the app in a local Docker container. Agents do not build or run it: image builds and container validation run in the PR's CI ([testing](testing.md#native-linux-host)).

1. **Clone and Prepare**:
   ```powershell
   git clone https://github.com/Lukas-Beike/pacecraft.git
   cd pacecraft
   Copy-Item .env.example .env
   New-Item -ItemType Directory -Force .\data
   ```
2. **Build Local Image**:
   ```powershell
   docker build -t pacecraft:local .
   ```
3. **Run Local Container**:
   ```powershell
   docker run -d --name pacecraft `
     --restart unless-stopped `
     --read-only `
     --security-opt no-new-privileges:true `
     --cap-drop=ALL `
     -p 8090:8090 `
     -v "${PWD}\data:/data" `
     --env-file .env `
     -e TZ=Europe/Berlin `
     pacecraft:local
   ```
4. Access `http://localhost:8090` in your browser. Inspect logs using `docker logs -f pacecraft`.
