---
title: Submit a Recipe
hide:
  - toc
---

# Submit a Recipe

<p class="cb-page-intro">
Send a link, photos, or a PDF for private review. Nothing is published automatically.
</p>

<div class="cb-upload-app" data-upload-app data-mode="submit">
  <section class="cb-upload-panel" aria-label="Recipe submission">
    <p class="cb-access-identity" data-identity-line></p>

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
      <noscript><p class="cb-field-hint">Basic form: choose all files in one visit to the picker. Sending opens the receipt on a new page.</p></noscript>
      <label for="recipe-source">Recipe link <span>(optional)</span></label>
      <input id="recipe-source" name="source_url" type="url" pattern="[Hh][Tt][Tt][Pp][Ss]?://.+" title="Use a full http:// or https:// address" maxlength="500" placeholder="https://example.com/apple-pie" autocapitalize="none" spellcheck="false" data-source-input>
      <p class="cb-field-hint">You can send just a link. If the page needs a login or hides the recipe, attach a photo or a PDF that shows the ingredients and steps.</p>

      <label class="cb-file-picker" for="recipe-files" data-file-picker>
        <span class="cb-file-picker__icon" aria-hidden="true">＋</span>
        <strong>Choose or drop photos and PDFs</strong>
        <span>JPEG, PNG, WebP, or PDF · up to 20 files · 15 MB per photo · 25 MB per PDF · 90 MB total</span>
      </label>
      <input class="cb-visually-hidden" id="recipe-files" name="files" type="file" accept="image/jpeg,image/png,image/webp,application/pdf" multiple data-file-input>
      <p class="cb-field-hint">Add pages together or one at a time, or paste a screenshot. Use Up and Down to put them in reading order before sending.</p>
      <div class="cb-selected-files" data-selected-files aria-live="polite"></div>
      <p class="cb-form-status" data-file-feedback role="status"></p>

      <label for="recipe-title">Recipe name <span>(optional)</span></label>
      <input id="recipe-title" name="title" type="text" minlength="2" maxlength="120" placeholder="Grandma's apple pie">
      <p class="cb-field-hint">Leave this blank and we’ll use the name on the card. The reviewer can name it too.</p>

      <label for="recipe-notes">Notes for the reviewer <span>(optional)</span></label>
      <textarea id="recipe-notes" name="notes" rows="2" maxlength="5000" placeholder="Missing steps, family notes, or anything else that helps."></textarea>

      <div class="cb-form-footer">
        <p>If automatic drafting is enabled, your files, notes, and link may be sent to OpenRouter and its model provider. Leave out anything you don’t want to share with them.</p>
        <button class="md-button md-button--primary" type="submit" data-submit-button>Send for review</button>
      </div>
      <progress class="cb-upload-progress" aria-label="Recipe upload" data-upload-progress hidden></progress>
      <p class="cb-form-status" data-upload-status role="status"></p>
    </form>
  </section>
</div>
