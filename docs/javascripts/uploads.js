(() => {
  "use strict";

  const MAX_FILES = 20;
  const IMAGE_LIMIT = 15 * 1024 * 1024;
  const DOCUMENT_LIMIT = 25 * 1024 * 1024;
  const BATCH_LIMIT = 90 * 1024 * 1024;

  const root = document.querySelector("[data-upload-app]");
  if (!root) return;

  const mode = root.dataset.mode;
  const isAdmin = mode === "admin";

  const setStatus = (element, message, kind = "") => {
    if (!element) return;
    element.textContent = message;
    element.dataset.kind = kind;
  };

  const errorMessage = async (response) => {
    try {
      const body = await response.json();
      if (typeof body.detail === "string") return body.detail;
    } catch {
      // A body we cannot read is not a reason to say nothing.
    }
    if (response.status === 401) return "Cloudflare Access authentication is required.";
    if (response.status === 403) return "This request was refused from here.";
    if (response.status === 404) return "That page no longer exists.";
    return `The request could not be completed (${response.status}).`;
  };

  const request = async (url, options = {}) => {
    const response = await fetch(url, { credentials: "same-origin", ...options });
    // 401 means "we do not know who you are" — worth showing the sign-in panel
    // for. A 403 is a refusal of the request itself (a rejected Origin, a denied
    // submitter) and belongs inline, next to the thing that failed.
    if (isAdmin && response.status === 401) {
      showAccessRequired(await errorMessage(response));
    }
    return response;
  };

  const formatBytes = (bytes) => {
    if (bytes < 1024 * 1024) return `${Math.ceil(bytes / 1024)} KB`;
    return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
  };

  const makeElement = (tag, className, text = "") => {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text) element.textContent = text;
    return element;
  };

  const isPdf = (file) => file.type === "application/pdf" || /\.pdf$/i.test(file.name);

  // Suggest a name locally from a readable URL path; never fetch the link or
  // use its query parameters, fragment, or an opaque recipe ID as a title.
  const linkTitle = (source) => {
    try {
      const url = new URL(source);
      if (!["http:", "https:"].includes(url.protocol)) return "";
      const leaf = decodeURIComponent(url.pathname.split("/").filter(Boolean).pop() || "");
      if (/^[\da-f-]{16,}$/i.test(leaf)) return "";
      const name = leaf.replace(/\.html?$/i, "").replace(/[-_]+/g, " ").trim();
      if (name.length < 2 || name.length > 120 || !/\p{L}{2}/u.test(name)) return "";
      if (!/^[\p{L}\p{M}\d '’]+$/u.test(name) || /^(index|recipe|recipes|print|view)$/i.test(name)) return "";
      return name.charAt(0).toUpperCase() + name.slice(1);
    } catch {
      return "";
    }
  };

  /* ---------------------------------------------------------------- *
   * Submitting is public: no session check, no sign-in, no gating.    *
   * ---------------------------------------------------------------- */

  const uploadForm = root.querySelector("[data-upload-form]");
  if (uploadForm) {
    const fileInput = root.querySelector("[data-file-input]");
    const fileFeedback = root.querySelector("[data-file-feedback]");
    const selectedFiles = root.querySelector("[data-selected-files]");
    const uploadStatus = root.querySelector("[data-upload-status]");
    const progress = root.querySelector("[data-upload-progress]");
    const submitButton = root.querySelector("[data-submit-button]");
    const sourceInput = root.querySelector("[data-source-input]");
    const acceptedTypes = fileInput.accept.split(",");
    const files = [];
    let refusal = "";
    const titleInput = uploadForm.elements.namedItem("title");
    let titleEdited = Boolean(titleInput.value);
    titleInput.addEventListener("input", () => { titleEdited = true; });

    const describeSelection = () => {
      if (!selectedFiles) return;
      if (!files.length) {
        selectedFiles.replaceChildren(
          makeElement("p", "cb-selected-files__empty", "No files chosen — a recipe link on its own is fine."),
        );
        return;
      }
      const list = document.createElement("ul");
      files.forEach((file, index) => {
        const item = document.createElement("li");
        const actions = makeElement("span", "cb-selected-files__actions");
        if (files.length > 1) {
          for (const [direction, delta] of [["up", -1], ["down", 1]]) {
            const next = index + delta;
            const move = makeElement("button", "cb-link-button", direction === "up" ? "Up" : "Down");
            move.type = "button";
            move.dataset.move = direction;
            move.setAttribute("aria-label", `Move ${file.name} ${direction}`);
            move.disabled = next < 0 || next >= files.length;
            move.addEventListener("click", () => {
              [files[index], files[next]] = [files[next], files[index]];
              describeSelection();
              const row = selectedFiles.querySelectorAll("li")[next];
              (row.querySelector(`[data-move="${direction}"]:enabled`) || row.querySelector("[data-move]:enabled")).focus();
            });
            actions.append(move);
          }
        }
        const remove = makeElement("button", "cb-link-button", "Remove");
        remove.type = "button";
        remove.dataset.remove = "";
        remove.setAttribute("aria-label", `Remove ${file.name}`);
        remove.addEventListener("click", () => {
          files.splice(index, 1);
          describeSelection();
          const remaining = selectedFiles.querySelectorAll("[data-remove]");
          (remaining[index] || remaining[index - 1] || fileInput).focus();
        });
        actions.append(remove);
        item.append(
          makeElement("span", "cb-selected-files__kind", isPdf(file) ? "PDF" : "Photo"),
          makeElement("span", "cb-selected-files__name", file.name),
          makeElement("span", "cb-selected-files__size", formatBytes(file.size)),
          actions,
        );
        list.append(item);
      });
      selectedFiles.replaceChildren(
        makeElement(
          "p",
          "cb-selected-files__summary",
          `${files.length} file${files.length === 1 ? "" : "s"} selected`,
        ),
        list,
      );
    };

    const additionProblem = (file, total) => {
      if (files.length >= MAX_FILES) return `the limit is ${MAX_FILES} files`;
      if (!file.size) return `${file.name} is empty`;
      // Generic/absent MIME is common on mobile. If metadata is inconclusive,
      // leave the final decision to the API, which checks the actual bytes.
      const specificType = file.type && file.type !== "application/octet-stream";
      if (!acceptedTypes.includes(file.type) && !/\.(jpe?g|png|webp|pdf)$/i.test(file.name)
          && (specificType || /\.hei[cf]$/i.test(file.name))) {
        return `${file.name} needs to be exported as JPEG, PNG, WebP, or PDF`;
      }
      if (file.size > (isPdf(file) ? DOCUMENT_LIMIT : IMAGE_LIMIT)) {
        return `${file.name} exceeds the ${isPdf(file) ? "25 MB PDF" : "15 MB photo"} limit`;
      }
      if (total + file.size > BATCH_LIMIT) return `${file.name} would exceed the 90 MB total`;
      return "";
    };

    const addFiles = (incoming) => {
      if (fileInput.disabled) return;
      let total = files.reduce((sum, f) => sum + f.size, 0);
      const rejected = [];
      for (const file of incoming) {
        const problem = additionProblem(file, total);
        if (problem) rejected.push(problem);
        else {
          files.push(file);
          total += file.size;
        }
      }
      describeSelection();
      const message = rejected.length ? `Not added: ${rejected[0]}.` : "";
      const more = rejected.length > 1 ? ` ${rejected.length - 1} more skipped.` : "";
      setStatus(fileFeedback, message + more, message ? "error" : "");
    };

    fileInput.addEventListener("change", () => {
      addFiles(fileInput.files);
      fileInput.value = "";
    });
    const picker = root.querySelector("[data-file-picker]");
    picker.addEventListener("dragover", (event) => {
      if (!Array.from(event.dataTransfer.types).includes("Files")) return;
      event.preventDefault();
      picker.classList.add("is-dragging");
      event.dataTransfer.dropEffect = fileInput.disabled ? "none" : "copy";
    });
    picker.addEventListener("dragleave", (event) => {
      if (!picker.contains(event.relatedTarget)) picker.classList.remove("is-dragging");
    });
    picker.addEventListener("drop", (event) => {
      picker.classList.remove("is-dragging");
      if (!event.dataTransfer.files.length) return;
      event.preventDefault();
      addFiles(event.dataTransfer.files);
    });
    uploadForm.addEventListener("paste", (event) => {
      const data = event.clipboardData;
      if (!data?.files.length) return;
      // Rich clipboard contents often include text as well as an image. In a
      // text field, preserve the ordinary paste the visitor requested.
      if (event.target.matches("textarea, input:not([type=file])") && data.getData("text/plain")) return;
      event.preventDefault();
      addFiles(data.files);
    });
    if (sourceInput) {
      sourceInput.addEventListener("input", () => {
        if (!titleEdited) titleInput.value = linkTitle(sourceInput.value);
        if (!refusal) setStatus(uploadStatus, "");
      });
    }

    // Fetch doesn't expose upload progress. Same-origin XHR sends the same
    // cookies and multipart body, and separates bytes sent from receipt.
    const sendRecipe = (body) => new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open("POST", "/api/submissions");
      xhr.responseType = "json";
      if (files.length) {
        progress.removeAttribute("value");
        progress.hidden = false;
        xhr.upload.onprogress = ({ lengthComputable, loaded, total }) => {
          if (lengthComputable && total) progress.value = loaded / total;
        };
        xhr.upload.onload = () => {
          progress.hidden = true;
          setStatus(uploadStatus, "Files transferred. Waiting for confirmation…");
        };
      }
      xhr.onload = () => resolve(xhr);
      xhr.onerror = xhr.onabort = () => reject(new Error("No upload response"));
      xhr.send(body);
    });

    uploadForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (submitButton.disabled) return;
      if (!files.length && !sourceInput.value.trim()) {
        setStatus(uploadStatus, "Attach at least one photo or PDF, or paste a recipe link.", "error");
        return;
      }
      // Snapshot before disabling: FormData omits disabled controls.
      const body = new FormData(uploadForm);
      body.delete("files");
      for (const file of files) body.append("files", file);
      const controls = Array.from(uploadForm.elements).filter((element) => !element.disabled);
      controls.forEach((element) => { element.disabled = true; });
      setStatus(uploadStatus, files.length ? "Uploading your files…" : "Sending your recipe link…");
      try {
        const { status, response } = await sendRecipe(body);
        if (status < 200 || status >= 300) {
          const detail = typeof response?.detail === "string" ? response.detail : "Your submission could not be confirmed.";
          setStatus(uploadStatus, detail, "error");
          return;
        }
        if (!Array.isArray(response?.files)) throw new Error("Missing receipt");
        const count = response.files.length;
        uploadForm.reset();
        titleEdited = false;
        files.length = 0;
        setStatus(fileFeedback, "");
        describeSelection();
        setStatus(
          uploadStatus,
          count
            ? `Thank you — ${count} file${count === 1 ? "" : "s"} sent for review.`
            : "Thank you — your recipe link was sent for review.",
          "success",
        );
      } catch {
        setStatus(uploadStatus, "No confirmation received. Your entry is still here. Check your connection before trying again.", "error");
      } finally {
        progress.hidden = true;
        controls.forEach((element) => { element.disabled = false; });
        if (refusal) {
          submitButton.disabled = true;
          setStatus(uploadStatus, refusal, "error");
        }
      }
    });

    describeSelection();

    /* Personal links: /s/<guid> reaches this page without going through
       Cloudflare, and ?k=<guid> does the same on /submit/. Either way the
       service plants the cookie and knows who you are. */

    const bookmarkPanel = root.querySelector("[data-bookmark]");
    const bookmarkLink = root.querySelector("[data-bookmark-link]");
    const bookmarkStatus = root.querySelector("[data-bookmark-status]");
    const copyButton = root.querySelector("[data-copy-link]");
    const dragLink = root.querySelector("[data-bookmark-drag]");

    const linkGuid = (() => {
      const fromPath = window.location.pathname.match(/^\/s\/([a-f0-9]{32})\/?$/i);
      if (fromPath) return fromPath[1].toLowerCase();
      const fromQuery = new URLSearchParams(window.location.search).get("k") || "";
      return fromQuery.trim().toLowerCase();
    })();

    const showBookmark = (guid) => {
      if (!bookmarkPanel) return;
      const url = `${window.location.origin}/s/${guid}`;
      bookmarkPanel.hidden = false;
      if (bookmarkLink) bookmarkLink.textContent = url;
      if (dragLink) dragLink.href = url;
    };

    if (copyButton) {
      copyButton.addEventListener("click", async () => {
        const url = bookmarkLink ? bookmarkLink.textContent : "";
        try {
          await navigator.clipboard.writeText(url);
          setStatus(bookmarkStatus, "Copied — paste it into your bookmarks.", "success");
        } catch {
          // No clipboard API (older browser, or not a secure context): select
          // the text so it can still be copied by hand.
          const selection = window.getSelection();
          const range = document.createRange();
          range.selectNodeContents(bookmarkLink);
          selection.removeAllRanges();
          selection.addRange(range);
          setStatus(bookmarkStatus, "Selected — copy it with Ctrl/Cmd+C.", "success");
        }
      });
    }

    // Say who we think you are, surface a refusal before you pick files, and
    // point anyone who just signed in at their personal link.
    request(`/api/submitter${linkGuid ? `?k=${encodeURIComponent(linkGuid)}` : ""}`)
      .then((response) => (response.ok ? response.json() : null))
      .then((who) => {
        if (!who) return;
        const identityLine = root.querySelector("[data-identity-line]");
        if (who.identified && identityLine) {
          identityLine.textContent = `Submitting as ${who.email}`;
        }
        if (who.refusal) {
          refusal = who.refusal;
          if (submitButton) submitButton.disabled = true;
          setStatus(uploadStatus, who.refusal, "error");
          return;
        }
        if (who.identified && who.guid && who.via === "cloudflare") {
          showBookmark(who.guid);
        }
      })
      .catch(() => {});
  }

  /* ---------------------------------------------------------------- *
   * Reviewing is private: Cloudflare Access, then the queue.          *
   * ---------------------------------------------------------------- */

  const authPanel = root.querySelector("[data-auth-panel]");
  const privatePanel = root.querySelector("[data-private-panel]");
  const authStatus = root.querySelector("[data-auth-status]");
  const accessIdentity = root.querySelector("[data-access-identity]");
  const reviewQueue = root.querySelector("[data-review-queue]");
  const queueStatus = root.querySelector("[data-queue-status]");
  let sessionInfo = { email: "", can_publish: false, publish_ready: false };

  function showAccessRequired(message = "Cloudflare Access authentication is required.") {
    if (!authPanel || !privatePanel) return;
    authPanel.hidden = false;
    privatePanel.hidden = true;
    setStatus(authStatus, message, "error");
  }

  function showPrivatePanel(session = {}) {
    if (!authPanel || !privatePanel) return;
    authPanel.hidden = true;
    privatePanel.hidden = false;
    sessionInfo = {
      email: session.email || "",
      can_publish: Boolean(session.can_publish),
      publish_ready: Boolean(session.publish_ready),
    };
    if (accessIdentity) {
      accessIdentity.textContent = sessionInfo.email
        ? `Signed in with Cloudflare Access as ${sessionInfo.email}`
        : "Signed in with Cloudflare Access";
    }
    loadQueue();
    loadPeople();
  }

  root.querySelectorAll("[data-retry-auth]").forEach((button) => {
    button.addEventListener("click", () => {
      window.location.reload();
    });
  });

  /* Who has submitted, and the ability to turn them away afterwards. */

  const peopleList = root.querySelector("[data-people-list]");
  const peopleStatus = root.querySelector("[data-people-status]");

  const renderPeople = (submitters) => {
    if (!peopleList) return;
    peopleList.replaceChildren();
    if (!submitters.length) {
      peopleList.append(makeElement("p", "cb-people__empty", "Nobody has submitted yet."));
      return;
    }

    submitters.forEach((person) => {
      const denied = person.status === "denied";
      const row = makeElement("div", `cb-person${denied ? " cb-person--denied" : ""}`);
      const details = document.createElement("div");
      const count = (person.submissions || []).length;
      details.append(
        makeElement("strong", "", person.email),
        makeElement(
          "span",
          "cb-person__meta",
          `${count} submission${count === 1 ? "" : "s"} · last active ${new Date(
            person.last_seen,
          ).toLocaleDateString()}${denied ? " · denied" : ""}`,
        ),
        makeElement("span", "cb-person__guid", person.guid),
      );

      const action = makeElement(
        "button",
        denied ? "cb-link-button" : "cb-danger-button",
        denied ? "Allow again" : "Deny & delete",
      );
      action.type = "button";
      action.addEventListener("click", async () => {
        const verb = denied ? "allow" : "deny";
        if (
          verb === "deny" &&
          !window.confirm(
            `Deny ${person.email} and delete all ${count} of their submission${
              count === 1 ? "" : "s"
            }?`,
          )
        ) {
          return;
        }
        action.disabled = true;
        const response = await request(
          `/admin/api/submitters/${encodeURIComponent(person.guid)}/${verb}`,
          { method: "POST" },
        );
        if (!response.ok) {
          setStatus(peopleStatus, await errorMessage(response), "error");
          action.disabled = false;
          return;
        }
        const body = await response.json();
        if (verb === "deny") {
          setStatus(
            peopleStatus,
            `Denied ${person.email}; deleted ${body.deleted.length} submission${
              body.deleted.length === 1 ? "" : "s"
            }.`,
            "success",
          );
        }
        loadQueue();
        loadPeople();
      });

      row.append(details, action);
      peopleList.append(row);
    });
  };

  async function loadPeople() {
    if (!peopleList) return;
    try {
      const response = await request("/admin/api/submitters");
      if (!response.ok) {
        setStatus(peopleStatus, await errorMessage(response), "error");
        return;
      }
      const body = await response.json();
      const total = body.submitters.length;
      setStatus(peopleStatus, `${total} ${total === 1 ? "person" : "people"}`);
      renderPeople(body.submitters);
    } catch {
      setStatus(peopleStatus, "The submitter list is unavailable.", "error");
    }
  }

  const renderQueuedFile = (item) => {
    const figure = document.createElement("figure");
    figure.className = `cb-queued-file cb-queued-file--${item.kind}`;

    const link = document.createElement("a");
    link.href = item.url;
    link.target = "_blank";
    link.rel = "noopener";
    link.title = item.kind === "document" ? "Open the PDF in a new tab" : "Open the original image";

    if (item.kind === "document") {
      const preview = document.createElement("embed");
      preview.type = "application/pdf";
      preview.src = item.url;
      preview.setAttribute("title", item.original_name);
      link.className = "cb-queued-file__document";
      link.append(preview, makeElement("span", "cb-pdf-badge", "PDF"));
    } else {
      const preview = document.createElement("img");
      preview.src = item.url;
      preview.alt = item.original_name;
      preview.loading = "lazy";
      link.append(preview);
    }

    const caption = document.createElement("figcaption");
    const details = document.createElement("div");
    details.append(
      makeElement("strong", "", item.original_name),
      makeElement(
        "span",
        "",
        item.kind === "document"
          ? `PDF · ${item.pages} page${item.pages === 1 ? "" : "s"} · ${formatBytes(item.size)}`
          : `${item.width}×${item.height} · ${formatBytes(item.size)}`,
      ),
    );

    const remove = makeElement("button", "cb-image-delete", "Delete");
    remove.type = "button";
    remove.addEventListener("click", async () => {
      if (!window.confirm(`Delete ${item.original_name}?`)) return;
      remove.disabled = true;
      const response = await request(item.url, { method: "DELETE" });
      if (response.ok) loadQueue();
      else {
        setStatus(queueStatus, await errorMessage(response), "error");
        remove.disabled = false;
      }
    });

    caption.append(details, remove);
    figure.append(link, caption);
    return figure;
  };

  const renderQueue = (submissions) => {
    if (!reviewQueue) return;
    reviewQueue.replaceChildren();
    if (!submissions.length) {
      const empty = makeElement("div", "cb-empty-state");
      empty.append(
        makeElement("strong", "", "No submissions waiting"),
        makeElement("p", "", "New recipe uploads will appear here."),
      );
      reviewQueue.append(empty);
      return;
    }

    submissions.forEach((submission) => {
      const card = makeElement("article", "cb-submission-card");
      const heading = makeElement("header", "cb-submission-card__heading");
      const titleGroup = document.createElement("div");
      titleGroup.append(
        makeElement(
          "span",
          "cb-submission-card__date",
          new Date(submission.uploaded_at).toLocaleString() +
            (submission.submitted_by ? ` · ${submission.submitted_by}` : ""),
        ),
        makeElement("h3", "", submission.title),
      );
      const deleteSubmission = makeElement("button", "cb-danger-button", "Delete submission");
      deleteSubmission.type = "button";
      deleteSubmission.addEventListener("click", async () => {
        if (!window.confirm(`Delete “${submission.title}” and all of its files?`)) return;
        deleteSubmission.disabled = true;
        const response = await request(`/admin/api/submissions/${encodeURIComponent(submission.id)}`, {
          method: "DELETE",
        });
        if (response.ok) loadQueue();
        else {
          setStatus(queueStatus, await errorMessage(response), "error");
          deleteSubmission.disabled = false;
        }
      });
      heading.append(titleGroup, deleteSubmission);
      card.append(heading);

      const generation = submission.generation;
      if (generation?.status === "ready" &&
          generation.url === `/admin/api/submissions/${encodeURIComponent(submission.id)}/recipe.md`) {
        if (generation.description) {
          card.append(makeElement("p", "cb-draft-description", generation.description));
        }
        const actions = makeElement("div", "cb-draft-actions");
        const link = makeElement("a", "md-button", "Download Markdown draft");
        link.href = generation.url;
        link.download = "recipe.md";
        const preview = makeElement("a", "md-button", "Preview draft");
        preview.href = `/admin/api/submissions/${encodeURIComponent(submission.id)}/preview`;
        preview.target = "_blank";
        preview.rel = "noopener";
        actions.append(link, preview);
        card.append(actions);

        const publication = submission.publication;
        if (publication) {
          const shortCommit = String(publication.commit || "").slice(0, 7);
          const published = makeElement("p", "cb-publication", "Published: ");
          const liveLink = makeElement("a", "", publication.url || "");
          liveLink.href = publication.url || "#";
          liveLink.target = "_blank";
          liveLink.rel = "noopener";
          published.append(liveLink, ` · commit ${shortCommit}`);
          card.append(published);
        } else if (sessionInfo.can_publish) {
          const category = document.createElement("select");
          category.setAttribute("aria-label", "Recipe category");
          for (const [value, label] of [
            ["baking", "Baking & Sweets"],
            ["mains", "Weeknight Mains"],
            ["apps", "Apps & Sides"],
          ]) {
            const option = document.createElement("option");
            option.value = value;
            option.textContent = label;
            category.append(option);
          }
          const publish = makeElement("button", "md-button md-button--primary", "Publish to site");
          publish.type = "button";
          publish.disabled = !sessionInfo.publish_ready;
          publish.addEventListener("click", async () => {
            if (!window.confirm(
              `Publish “${submission.title}” to the live cookbook? This commits the draft to the repository; the site rebuilds in a few minutes.`,
            )) return;
            publish.disabled = true;
            category.disabled = true;
            const response = await request(
              `/admin/api/submissions/${encodeURIComponent(submission.id)}/publish`,
              {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ category: category.value }),
              },
            );
            if (!response.ok) {
              setStatus(queueStatus, await errorMessage(response), "error");
              publish.disabled = false;
              category.disabled = false;
              return;
            }
            const body = await response.json();
            await loadQueue();
            setStatus(
              queueStatus,
              `Published “${submission.title}” in commit ${String(body.commit).slice(0, 7)}. The site rebuilds in a few minutes.`,
              "success",
            );
          });
          actions.append(category, publish);
          if (!sessionInfo.publish_ready) {
            card.append(makeElement(
              "p",
              "cb-publication-hint",
              "Publishing needs a GitHub token configured on the upload service.",
            ));
          }
        }
      } else if (["queued", "processing", "failed"].includes(generation?.status)) {
        const hint = generation.status === "failed" ? " Review the originals below." : "";
        card.append(makeElement("p", "", `Markdown draft: ${generation.status}.${hint}`));
      }

      if (submission.source_url) {
        const source = document.createElement("p");
        source.className = "cb-submission-card__source";
        const sourceLink = document.createElement("a");
        sourceLink.href = submission.source_url;
        sourceLink.target = "_blank";
        sourceLink.rel = "noopener noreferrer";
        sourceLink.textContent = submission.source_url;
        source.append("Recipe link: ", sourceLink);
        card.append(source);
      }

      if (submission.notes) {
        card.append(makeElement("p", "cb-submission-card__notes", submission.notes));
      }

      const files = submission.files || [];
      if (!files.length) {
        card.append(makeElement("p", "cb-submission-card__notes", "No files attached — link only."));
      } else {
        const grid = makeElement("div", "cb-upload-image-grid");
        files.forEach((item) => grid.append(renderQueuedFile(item)));
        card.append(grid);
      }

      reviewQueue.append(card);
    });
  };

  async function loadQueue() {
    if (!reviewQueue) return;
    setStatus(queueStatus, "Loading submissions…");
    try {
      const response = await request("/admin/api/submissions");
      if (!response.ok) {
        setStatus(queueStatus, await errorMessage(response), "error");
        return;
      }
      const body = await response.json();
      const total = body.submissions.length;
      setStatus(queueStatus, `${total} submission${total === 1 ? "" : "s"}`);
      renderQueue(body.submissions);
    } catch {
      setStatus(queueStatus, "The review queue is unavailable.", "error");
    }
  }

  const refreshButton = root.querySelector("[data-refresh]");
  if (refreshButton) refreshButton.addEventListener("click", loadQueue);

  if (isAdmin) {
    request("/admin/api/session")
      .then(async (response) => {
        if (!response.ok) {
          showAccessRequired(await errorMessage(response));
          return null;
        }
        return response.json();
      })
      .then((session) => {
        if (!session) return;
        if (session.authenticated) showPrivatePanel(session);
        else showAccessRequired();
      })
      .catch(() => {
        showAccessRequired("The upload service is unavailable.");
      });
  }
})();
