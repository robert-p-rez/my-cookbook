---
title: Submit a Recipe
hide:
  - toc
---

# Submit a Recipe

<p class="cb-page-intro">
Send photos of a recipe card or clipping, attach a PDF, or paste a recipe link.
Your submission goes into a private review queue. Nothing is published to the cookbook automatically.
</p>

<div class="cb-upload-app" data-upload-app data-mode="submit">
  <section class="cb-upload-panel">
    <div class="cb-panel-heading">
      <div>
        <p class="cb-eyebrow">New submission</p>
        <h2>Send a recipe</h2>
      </div>
      <p class="cb-access-identity" data-identity-line>Private until it is reviewed.</p>
    </div>

    <aside class="cb-bookmark" data-bookmark hidden>
      <p class="cb-eyebrow">You're in</p>
      <p class="cb-bookmark__text">
        Cloudflare confirmed your email this time, so it won't need to again —
        this link is yours, and works on its own.
      </p>
      <code class="cb-bookmark__link" data-bookmark-link></code>
      <div class="cb-bookmark__actions">
        <button class="md-button md-button--primary" type="button" data-copy-link>Copy my link</button>
        <a class="cb-bookmark__drag" draggable="true" href="#" data-bookmark-drag>Drag me to your bookmarks bar</a>
      </div>
      <p class="cb-form-status" data-bookmark-status role="status"></p>
    </aside>

    <form data-upload-form method="post" action="/api/submissions" enctype="multipart/form-data">
      <noscript><p class="cb-field-hint">Basic form: choose all files in one visit to the picker and enter a recipe name. Sending opens the receipt on a new page.</p></noscript>
      <label for="recipe-source">Recipe link <span>(optional)</span></label>
      <input id="recipe-source" name="source_url" type="url" maxlength="500" placeholder="https://www.budgetbytes.com/french-onion-chicken/" data-source-input>
      <p class="cb-field-hint">A link is enough. If the address includes a recipe name, we’ll fill it in below.</p>

      <label class="cb-file-picker" for="recipe-files" data-file-picker>
        <span class="cb-file-picker__icon" aria-hidden="true">＋</span>
        <strong>Choose or drop photos and PDFs</strong>
        <span>JPEG, PNG, WebP, or PDF · up to 20 files · 15 MB per photo · 25 MB per PDF · 90 MB total</span>
      </label>
      <input class="cb-visually-hidden" id="recipe-files" name="files" type="file" accept="image/jpeg,image/png,image/webp,application/pdf" multiple data-file-input>
      <p class="cb-field-hint">Add pages together or one at a time, or paste a screenshot while a field is selected. Pages are sent in the order shown.</p>
      <div class="cb-selected-files" data-selected-files aria-live="polite"></div>
      <p class="cb-form-status" data-file-feedback role="status"></p>

      <label for="recipe-title">Recipe name</label>
      <input id="recipe-title" name="title" type="text" minlength="2" maxlength="120" placeholder="Grandma's apple pie" required>

      <label for="recipe-notes">Notes for the reviewer <span>(optional)</span></label>
      <textarea id="recipe-notes" name="notes" rows="4" maxlength="5000" placeholder="Photo order, missing steps, family notes, or anything else that helps."></textarea>

      <div class="cb-form-footer">
        <p>Include at least one file or a recipe link. If automatic drafting is enabled, your photos, PDFs, notes, and links may be sent to OpenRouter and its model provider to prepare a recipe draft for the reviewer. Leave out anything you don’t want to share with them.</p>
        <button class="md-button md-button--primary" type="submit" data-submit-button>Send for review</button>
      </div>
      <progress class="cb-upload-progress" aria-label="Recipe upload" data-upload-progress hidden></progress>
      <p class="cb-form-status" data-upload-status role="status"></p>
    </form>
  </section>
</div>
