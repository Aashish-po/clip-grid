                    <p>For a fresh install, use a short, permanent folder. Install <a
                            href="https://git-scm.com/downloads">Git</a>,
                        <a href="https://www.python.org/downloads/">Python</a> (3.11 or newer recommended),
                        <a href="https://nodejs.org/en/download">Node.js LTS with npm</a> (24 LTS works) and
                        <a href="https://ffmpeg.org/download.html">FFmpeg</a>. Put both <code>ffmpeg</code> and
                        <code>ffprobe</code> on your PATH. Open a new terminal and run the block for your system.
                    </p>
<h2>Check your tools before installing</h2>
<pre><code>git --version
node --version
npm --version
ffmpeg -version
ffprobe -version</code></pre>
<p>Each command should print a version. Check Python with <code>py -3.11 --version</code> on Windows or <code>python3 --version</code> on macOS and Linux. If a command is missing, reopen the terminal after installing the tool. FFmpeg and FFprobe usually share the same <code>bin</code> folder.</p>
<p>The installation commands below assume a new folder. If you already have clips, see <a href="admin.html#before-an-update">the backup checklist</a> before updating your installation.</p>
                    <h2>Windows PowerShell</h2>
                    <p>These commands use Python 3.11. Match <code>-3.11</code> to your installed version.</p>
                    <pre><code>git clone https://github.com/Aashish-po/clip-grid.git C:\clipgrid
Set-Location C:\clipgrid
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
npm --prefix ui ci
npm --prefix ui run build
.\.venv\Scripts\python.exe -m app.server --open-browser</code></pre>
                    <h2>macOS or Linux</h2>
                    <pre><code>git clone https://github.com/Aashish-po/clip-grid.git ~/clipgrid
cd ~/clipgrid
bash scripts/setup.sh
source .venv/bin/activate
npm --prefix ui ci
npm --prefix ui run build
python -m app.server --open-browser</code></pre>
                    <p>Leave the server running and open the <a href="http://127.0.0.1:8090/app">Dashboard</a>. The
                        default local owner has full access without signing in. Keep this server private.</p>
                    <p>To restart later, return to the project folder and repeat the last command. On macOS or Linux,
                        activate the environment first. If port 8090 is busy, set <code>CLIPGRID_PORT</code> in
                        <code>.env</code> and restart. See the <a
                            href="https://github.com/Aashish-po/clip-grid/blob/HEAD/.env.example">configuration
                            examples</a> and <a
                            href="readme.html">README</a>.</p>
                    <h2 id="shortcut">Create a shortcut</h2>
                    <p>On the computer running a local installation outside Docker, open <a
                            href="http://127.0.0.1:8090/app/settings#local-app-title">Settings, Local Desktop
                            Controls</a> and select <strong>Create shortcut</strong>. Look on the Windows Desktop or
                        Start menu, the macOS Desktop or the Linux applications menu. Wait for jobs to finish before
                        choosing <strong>Close ClipGrid</strong>.</p>
<h2>Check the first launch</h2>
<p>Look for <strong>Video link</strong> on the Dashboard. Try <a href="first-clip.html">one local recording</a> before adding online services. That way you can check transcription and rendering independently of a video site's availability.</p>
<details><summary>The browser says it cannot connect</summary>
<p>Check the server terminal for a startup error and the address it printed. If you chose port 8766, open <code>http://127.0.0.1:8766/app</code>. A phone's loopback address points to the phone itself. Use the browser on the computer running ClipGrid for this check.</p></details>
<details><summary>The server starts but the interface is missing</summary>
<p>From the folder containing <code>requirements.txt</code>, run <code>npm --prefix ui ci</code> followed by <code>npm --prefix ui run build</code>. After both finish successfully, restart the server so it can find <code>ui/dist</code>. Opening the repository's <code>index.html</code> takes you to this handbook.</p></details>
