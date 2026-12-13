<p>
  The local owner automatically has access to <strong>Account</strong> then
  <a href="http://127.0.0.1:8090/admin">Admin</a> for accounts, storage and
  speech models. A non-admin may see a 404 there. Visit
  <a href="http://127.0.0.1:8090/app/settings">Settings</a> to check updates,
  change AI providers or manage integrations. Compare versions on
  <a href="https://github.com/Aashish-po/clip-grid/releases">Releases</a>.
</p>
<h2>Set up a shared instance</h2>
<ol>
  <li>
    For a shared server, the operator sets <code>CLIPGRID_ACCOUNTS=1</code> in
    <code>.env</code> and restarts. Follow the
    <a href="deploy.html">deployment instructions</a> before giving others
    access. Keep unauthenticated installations private.
  </li>
  <li>
    <a href="http://127.0.0.1:8090/signup">Sign up</a> on the instance, then
    <a href="http://127.0.0.1:8090/login">sign in</a>. Use
    <a href="http://127.0.0.1:8090/reset">password reset</a> for recovery and
    <strong>Account</strong> then <strong>Sign out</strong> when finished.
  </li>
  <li>
    To grant access, the operator runs
    <code>python -m app.admin grant EMAIL</code> in the project's virtual
    environment. Replace <code>EMAIL</code> with the registered address of the
    intended admin. With Docker Compose, use
    <code>docker compose exec app python -m app.admin grant EMAIL</code>.
  </li>
</ol>
<p>
  Check access with <code>python -m app.admin list</code>. To remove admin
  rights, use <code>python -m app.admin revoke EMAIL</code>.
</p>
<h2>Check access after setup</h2>
<p>
  Sign in with the newly promoted account, open the account menu and select
  <strong>Admin</strong>. Use <strong>Refresh</strong> to reload the account
  list, storage information and speech models. Return to the Dashboard through
  <strong>Back to App</strong>.
</p>
<p>
  If the panel is missing, compare the address in your browser with the instance
  where you ran the command. A local Python process and a Docker container can
  use different databases. For Compose, run
  <code>docker compose exec app python -m app.admin list</code> from the
  deployment folder.
</p>
<h2 id="before-an-update">Before an update</h2>
<ol>
  <li>
    Check <a href="scheduler.html">pending deliveries</a>, finish live captures
    and wait for active renders. Note a recent project and clip you can play
    after the update.
  </li>
  <li>
    Check the data folder under <strong>Storage</strong>. It may be on another
    drive. Include the configured media directory, database,
    <code>.env</code> and any <code>storage.json</code> in a private backup.
    Stop writes before copying local SQLite data.
  </li>
  <li>
    For Compose, follow the
    <a href="deploy.html#data-persistence--backups"
      >database and volume backup steps</a
    >. A checkout of the repository alone contains no database or recordings.
  </li>
  <li>
    Keep the old installation and backup separate. After the update, play the
    clip you noted, check the job history and confirm the expected accounts and
    settings are present before resuming work.
  </li>
</ol>
