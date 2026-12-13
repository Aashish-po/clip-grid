<p>
  Open
  <a href="http://127.0.0.1:8090/app/settings#webhook-title"
    >Settings, Webhooks &amp; Notifications</a
  >. Choose a destination and keep webhook URLs and bot tokens private.
</p>
<h2>Choose where alerts go</h2>
<ul>
  <li>
    <strong>Discord</strong>. In the channel's <strong>Integrations</strong>,
    <a
      href="https://support.discord.com/hc/en-us/articles/228383668-Intro-to-Webhooks"
      >create a webhook</a
    >
    and paste its URL into ClipGrid.
  </li>
  <li>
    <strong>Telegram</strong>. Create a bot with
    <a href="https://t.me/BotFather">BotFather</a>, start a chat with it or add
    it to the destination group, then enter its token and the
    <a href="https://core.telegram.org/bots/api#chat">Chat ID</a>.
  </li>
  <li>
    <strong>Custom</strong>. Use a trusted public HTTPS endpoint that accepts
    POST requests, such as an
    <a
      href="https://docs.n8n.io/integrations/builtin/core-nodes/n8n-nodes-base.webhook/"
      >n8n Webhook</a
    >
    production URL. ClipGrid rejects localhost and private network addresses.
  </li>
</ul>
<ol>
  <li>
    As the owner or admin, select <strong>Test</strong> and confirm receipt at
    the destination.
  </li>
  <li>
    Under <strong>Trigger Events</strong>, select from
    <code>clip.created</code>, <code>clip.updated</code>,
    <code>clip.published</code> and <code>job.completed</code>. Choose
    <strong>Save Webhooks</strong>.
  </li>
</ol>
<p>
  A successful test confirms connectivity only. Routine alerts for recording
  starts, finishes and failures may arrive regardless of the selected events.
</p>
<h2>Example workflow in n8n</h2>
<ol>
  <li>
    Add a Webhook node, choose <strong>POST</strong> and set it to respond
    immediately. Start with a workflow that only records the incoming test.
  </li>
  <li>
    Publish or activate the workflow and copy its production HTTPS URL into the
    custom webhook field. The temporary test URL only works while the editor is
    listening.
  </li>
  <li>
    Press <strong>Test</strong> in ClipGrid. Open the latest execution in n8n
    and inspect the request body. Look for <code>event</code> with the value
    <code>webhook.test</code> and read the message.
  </li>
  <li>
    Save the settings. During your next recording, compare a real alert with the
    test before adding filters. Routine notifications can have a simpler body.
    Keep the original message if an event field is absent.
  </li>
</ol>
<h2>When the test goes missing</h2>
<p>
  First check whether the receiving workflow logged a request. If it did,
  inspect the next step and its destination channel. If it did not, check the
  URL, workflow status and POST method. For Telegram, confirm that the bot can
  send a message to the specified chat. For Discord, verify that the webhook
  belongs to the intended channel.
</p>
<p>
  Keep screenshots of webhook settings and execution logs private. If a URL or
  bot token was shared accidentally, replace it at the provider, update ClipGrid
  and send a fresh test.
</p>
