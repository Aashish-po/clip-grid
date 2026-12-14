<p>
  YouTube, Instagram and TikTok are publishing destinations. Twitch and Kick are
  sources. For hosted use, follow the
  <a href="deploy.html">deployment guide</a>, set
  <code>CLIPGRID_PUBLIC_URL</code> to your public HTTPS origin and restart
  before copying redirect addresses.
</p>
<h2>Register the app and authorize a publisher</h2>
<ol>
  <li>
    In
    <a href="http://127.0.0.1:8090/app/settings#apps-title"
      >Settings, Connected Social Accounts</a
    >, the owner or admin chooses <strong>Set up</strong> or
    <strong>Manage</strong>. If setup is unavailable, ask your admin to
    configure the platform.
  </li>
  <li>
    Use <strong>Copy</strong> beside <strong>Authorised Redirect URI</strong>.
    Register that entire address in the platform console below. For a redirect
    error, compare the scheme, host, port, path and trailing slash exactly.
  </li>
  <li>
    Enter the app credentials in ClipGrid and choose
    <strong>Save credentials</strong>. <strong>Configured</strong> means the app
    is ready for account connections.
  </li>
  <li>
    Sign in to the platform and authorize the intended publishing account. Each
    ClipGrid user can connect up to five publishing accounts per platform.
    Repeat authorization for each additional account, choosing a different
    account or channel each time.
  </li>
</ol>
<h2>Platform instructions</h2>
<details>
  <summary>YouTube Shorts</summary>
  <ol>
    <li>
      Create a Google Cloud project and enable
      <a
        href="https://console.cloud.google.com/apis/library/youtube.googleapis.com"
        >YouTube Data API v3</a
      >.
    </li>
    <li>
      Configure the
      <a href="https://console.cloud.google.com/apis/credentials/consent"
        >OAuth consent screen</a
      >. Add <code>https://www.googleapis.com/auth/youtube.upload</code> and
      <code>https://www.googleapis.com/auth/youtube.readonly</code>. In testing,
      add the channel owner as a test user.
    </li>
    <li>
      In
      <a href="https://console.cloud.google.com/apis/credentials">Credentials</a
      >, create a Web application OAuth client. Register the URI ending in
      <code>/oauth/youtube/callback</code>. Enter the client ID and secret in
      ClipGrid and connect the channel owner.
    </li>
  </ol>
</details>
<details>
  <summary>Instagram Reels</summary>
  <ol>
    <li>
      Link the Instagram Creator or Business account to one Facebook Page in
      <a href="https://business.facebook.com/">Meta Business Suite</a>. Meta
      needs public HTTPS access to fetch rendered clips.
    </li>
    <li>
      In <a href="https://developers.facebook.com/apps">Meta for Developers</a>,
      create a business app with Facebook Login for Business. Create a user
      access token configuration for the Page and Instagram account with
      <code>instagram_basic</code>, <code>instagram_content_publish</code> and
      <code>pages_show_list</code>.
    </li>
    <li>
      Register the HTTPS URI ending in <code>/oauth/instagram/callback</code>.
      Enter the app ID, app secret and Login Configuration ID in ClipGrid.
      Connect through Facebook and select the linked Page.
    </li>
  </ol>
</details>
<details>
  <summary>TikTok</summary>
  <ol>
    <li>
      Create a Web app in
      <a href="https://developers.tiktok.com/apps">TikTok for Developers</a>.
      Add
      <a href="https://developers.tiktok.com/docs/en/login-kit-web"
        >Login Kit</a
      >
      and register the static HTTPS Web redirect ending in
      <code>/oauth/tiktok/callback</code>.
    </li>
    <li>
      Add Content Posting API, enable
      <a
        href="https://developers.tiktok.com/docs/en/content-posting-api-reference-direct-post"
        >Direct Post</a
      >
      and request <code>user.info.basic</code> and <code>video.publish</code>.
    </li>
    <li>
      Enter the client key and secret in ClipGrid. Submit the app for review
      with a demo of connecting and posting. Unaudited apps are limited to
      private posts.
    </li>
  </ol>
</details>
<h2>Check the connection without publishing</h2>
<p>
  Open <a href="http://127.0.0.1:8090/app/scheduler">Scheduler</a> and choose
  <strong>Schedule clips</strong>. Check the names under
  <strong>Publishing accounts</strong>. Choose <strong>Cancel</strong> to leave
  without sending a video.
</p>
<details>
  <summary>The provider reports a redirect mismatch</summary>
  <p>
    A default local YouTube setup may show
    <code>http://127.0.0.1:8090/oauth/youtube/callback</code>. Replacing the
    address with <code>localhost</code> changes the registered URI. Copy the
    current value from ClipGrid after any host or port change. For Instagram and
    TikTok Web, use the hosted HTTPS address.
  </p>
</details>
<details>
  <summary>The destination is missing or shows the wrong channel</summary>
  <p>
    Check which profile you authorized in the provider's account chooser. For
    YouTube, confirm that profile has a channel and is allowed as a test user.
    For Instagram, check that the Facebook user can manage the linked Page.
    Return to Settings and repeat authorization with the intended profile before
    queueing anything.
  </p>
</details>
