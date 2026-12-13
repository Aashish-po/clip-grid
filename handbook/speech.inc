                    <p>Speech models transcribe audio independently of your AI provider. English normally downloads
                        automatically (about 480 MB). Arabic is available separately (about 107 MB).</p>
                    <ol>
                        <li>As the owner or an <a href="admin.html">admin</a>, open <strong>Account</strong>, then <a
                                href="http://127.0.0.1:8090/admin">Admin</a> and find <strong>Speech Models</strong>.
                        </li>
                        <li>Choose <strong>Install</strong> beside the language. Wait for confirmation and use
                            <strong>Refresh</strong> to check the status. Dashboard jobs default to English. Installing
                            a model leaves that default unchanged.</li>
                    </ol>
                    <details>
                        <summary>Download from the terminal or configure another language</summary>
                        <p>If the status looks stale, run the English or Arabic command below from the project folder
                            with the virtual environment active. In PowerShell, replace <code>python</code> with
                            <code>.\.venv\Scripts\python.exe</code>.</p>
                        <pre><code>python -m app.fetch_model
python -m app.fetch_model ar</code></pre>
                        <p>Hindi (<code>hi</code>), Urdu (<code>ur</code>) and Nepali (<code>ne</code>) need compatible
                            model archives. For Hindi, set <code>CLIPGRID_ASR_MODEL_HI_URL</code> and the matching
                            <code>CLIPGRID_ASR_MODEL_HI_SHA256</code> in <code>.env</code>. Use <code>UR</code> or
                            <code>NE</code> in both names for the other languages. Check <a
                                href="https://github.com/Aashish-po/clip-grid/blob/HEAD/app/config.py">model
                                settings</a>, restart and install the language.</p>
                    </details>
<h2>Verify a language download</h2>
<p>For Arabic, run <code>python -m app.fetch_model ar</code> in the same environment as the server. If the Admin status still looks out of date after installation, run the command again to check whether the files are present. Confirm that the server and terminal use the same <code>CLIPGRID_DATA</code> and any custom <code>CLIPGRID_MODELS</code> folder.</p>
<p>For a configured language archive, use the corresponding code in the command. For example, after configuring both Hindi settings and restarting the server, run <code>python -m app.fetch_model hi</code>. If verification fails, check the archive version and checksum against the publisher's release before retrying.</p>
<h2>Why are the captions still wrong?</h2>
<ul>
  <li><strong>Wrong language.</strong> The Dashboard has no general language selector. Jobs that supply a language code can use its installed model. The language filter in Live now changes which streams appear.</li>
  <li><strong>Missing words.</strong> Try a local recording with a single clear speaker. YouTube jobs may reuse an existing transcript, so a URL may exercise a different path.</li>
  <li><strong>Words appear in the transcript only.</strong> Open the <a href="studio.html">clip editor</a>, enable burned captions and render again. Existing MP4 files retain the captions from their last render.</li>
</ul>
