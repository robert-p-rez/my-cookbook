---
title: Review Uploads
hide:
  - toc
---

# Review Uploads

<p class="cb-page-intro">
Review the original photos, PDFs, notes, and links here. When automatic drafting is enabled,
select Refresh to check the status, then download the Markdown draft or open a draft preview
when it’s ready. Check the ingredients, quantities, and steps against the originals before publishing.
If there’s no draft, use the originals as usual. Nothing is published automatically.
</p>

<p class="cb-page-intro">
<b>Preview draft</b> opens a script-free reading view of the draft. When publishing is
configured, the cookbook owner also sees <b>Publish to site</b>: pick a category and
commit the draft to the site repository. The live site rebuilds in a few minutes.
Only the owner account can publish; every other reviewer only gets the download and preview.
</p>

<div class="cb-upload-app" data-upload-app data-mode="admin">
  <section class="cb-auth-panel" data-auth-panel hidden>
    <div>
      <p class="cb-eyebrow">Admin access</p>
      <h2>Cloudflare Access required</h2>
      <p>This review queue is protected by Cloudflare Access. Open this page through the production domain and sign in with an allowed admin account.</p>
    </div>
    <div class="cb-access-actions">
      <button class="md-button md-button--primary" type="button" data-retry-auth>Check access again</button>
      <p class="cb-form-status" data-auth-status role="status"></p>
    </div>
  </section>

  <section class="cb-review-panel" data-private-panel hidden>
    <div class="cb-panel-heading">
      <div>
        <p class="cb-eyebrow">Private queue</p>
        <h2>Recipe submissions</h2>
      </div>
      <div class="cb-panel-actions">
        <p class="cb-access-identity" data-access-identity></p>
        <button class="cb-link-button" type="button" data-refresh>Refresh</button>
      </div>
    </div>
    <p class="cb-form-status" data-queue-status role="status"></p>

    <section class="cb-people">
      <header class="cb-people__heading">
        <h3>People</h3>
        <p class="cb-form-status" data-people-status role="status"></p>
      </header>
      <p class="cb-people__hint">
        Everyone who has confirmed an address with Cloudflare Access. Denying
        someone deletes everything they sent and blocks them from sending more.
      </p>
      <div class="cb-people-list" data-people-list></div>
    </section>

    <div class="cb-review-queue" data-review-queue></div>
  </section>
</div>
