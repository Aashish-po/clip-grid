<h2>Choose where the model runs</h2>
<p>
  For a first test, use a short recording without sensitive material. If you
  want to keep inference on your computer, start with Ollama or LM Studio. If
  you choose a hosted model, check your provider's API access and spending
  limits. A consumer chat subscription may have separate billing from API
  requests.
</p>
<ol>
  <li>
    As the local owner or admin, open
    <a href="http://127.0.0.1:8090/app/settings#ai-title"
      >Settings, AI Provider &amp; Models</a
    >
    and choose a <strong>Provider</strong>.
  </li>
  <li>
    For a cloud service, create a key in its console and enter it in
    <strong>API Key</strong>. The provider may receive transcript excerpts or
    video frames and may charge for requests. Review the
    <a href="privacy.html">privacy guide</a> before using private footage.
  </li>
  <li>
    Choose <strong>Fetch models</strong> and select the exact model ID, or enter
    it in <strong>Model IDs</strong>. For a custom API, choose its protocol and
    enter the service's <strong>Base URL</strong> and model IDs.
  </li>
  <li>
    Choose <strong>Save &amp; test</strong>. This saves your settings first and
    tests the first model. Look for <strong>Verified</strong>. If the test
    fails, check the ID, provider access and server address before retrying.
  </li>
</ol>
<details>
  <summary>Cloud provider keys and consoles</summary>
  <p>
    <a href="https://aistudio.google.com/apikey">Gemini</a>,
    <a href="https://platform.openai.com/api-keys">OpenAI</a>,
    <a href="https://console.anthropic.com">Anthropic</a>,
    <a href="https://console.groq.com/keys">Groq</a>,
    <a href="https://openrouter.ai/keys">OpenRouter</a>,
    <a href="https://console.x.ai">xAI</a>,
    <a href="https://platform.deepseek.com/api-keys">DeepSeek</a>,
    <a href="https://console.mistral.ai/api-keys">Mistral</a>,
    <a href="https://www.perplexity.ai/settings/api">Perplexity</a>,
    <a href="https://dashboard.cohere.com/api-keys">Cohere</a>,
    <a href="https://api.together.ai/settings/api-keys">Together AI</a>,
    <a href="https://fireworks.ai/account/api-keys">Fireworks</a>,
    <a href="https://cloud.cerebras.ai">Cerebras</a>,
    <a href="https://build.nvidia.com">NVIDIA</a>,
    <a href="https://platform.moonshot.ai/console/api-keys">Moonshot</a>,
    <a href="https://bailian.console.alibabacloud.com">Alibaba Cloud</a> and
    <a
      href="https://learn.microsoft.com/azure/ai-services/openai/how-to/create-resource"
      >Azure OpenAI</a
    >.
  </p>
</details>
<h2>Use a local model without an API key</h2>
<p>
  Start <a href="https://ollama.com/download">Ollama</a> on the computer running
  the ClipGrid backend. Run <code>ollama pull llama3.1</code>, choose Ollama at
  <code>http://127.0.0.1:11434/v1</code> and select <code>llama3.1</code>.
</p>
<p>
  For <a href="https://lmstudio.ai/download">LM Studio</a>, load a model on that
  computer and start its local server. Select LM Studio at
  <code>http://127.0.0.1:1234/v1</code>, fetch the loaded model and test it.
</p>
<h2 id="per-task-model">Per-Task Model Routing &amp; Failover</h2>
<ol>
  <li>
    In
    <a href="http://127.0.0.1:8090/app/settings#ai-title"
      >AI Provider &amp; Models</a
    >, add at least two model IDs from the same provider.
  </li>
  <li>
    For <strong>Clip Scoring &amp; Hook Detection</strong> and
    <strong>Caption &amp; Title Generation</strong>, choose a
    <strong>Primary Model</strong> and a different
    <strong>Backup Model (Failover)</strong>. Repeat for
    <strong>Interactive Assistant &amp; Refinements</strong> if needed.
  </li>
  <li>
    Use the provider's <strong>Save</strong> or
    <strong>Save &amp; test</strong> button to store these preferences.
  </li>
</ol>
<p>
  Normal clip generation currently tries up to five entries from the main
  comma-separated <strong>Model IDs</strong> list in order. Put your preferred
  model first there. The saved task preferences do not control that order.
</p>
<h2>Try two models on the same recording</h2>
<p>
  Suppose you want one model to find good openings and another to write short
  titles. Use <strong>Fetch models</strong> to find two text models you can
  access. Record their exact IDs so you can restore the original order.
</p>
<ol>
  <li>
    Test the first ID on its own. Look for <strong>Verified</strong>. Repeat
    with the second ID because a successful test checks only the first entry.
  </li>
  <li>
    Put both IDs back, separated by a comma. Put the model you want for ordinary
    clip generation first. Save the order and the task preferences together.
  </li>
  <li>
    Open a clip with a clear transcript in the
    <a href="http://127.0.0.1:8090/app/inbox">Inbox</a>. Preserve any copy you
    want to keep before choosing <strong>Generate with AI</strong>. Check the
    new title against what the speaker actually said.
  </li>
</ol>
<p>
  Over the last 30 days, latency is the average time per provider attempt,
  including failures. Each retry or fallback counts as a separate attempt.
  <strong>Failed</strong> counts unsuccessful attempts, and
  <strong>Fallbacks</strong> counts attempts using a fallback model.
</p>
<h2>When verification fails</h2>
<details>
  <summary>No local models appear</summary>
  <p>
    For Ollama, run <code>ollama list</code> on the machine running Ollama. For
    LM Studio, load the model and start its API server. The address
    <code>127.0.0.1</code> refers to the computer or container running the
    ClipGrid backend. A model running on your laptop may be unreachable from a
    hosted instance.
  </p>
</details>
<details>
  <summary>The provider accepts the key but rejects a request</summary>
  <p>
    Check that your account has access to the exact model ID and that it can
    generate text. For a custom endpoint, match the API protocol to the service.
    An OpenAI-compatible base URL usually ends in <code>/v1</code>. ClipGrid
    adds the operation path. For a rate limit, check the provider's usage page
    before repeating the test.
  </p>
</details>
