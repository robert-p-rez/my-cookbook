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
      return typeof body.detail === "string" ? body.detail : "The request could not be completed.";
    } catch {
      return "The request could not be completed.";
    }
  };

  const request = async (url, options = {}) => {
    const response = await fetch(url, { credentials: "same-origin", ...options });
    if (isAdmin && (response.status === 401 || response.status === 403)) {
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

  /* ---------------------------------------------------------------- *
   * Submitting is public: no session check, no sign-in, no gating.    *
   * ---------------------------------------------------------------- */

  const uploadForm = root.querySelector("[data-upload-form]");
  if (uploadForm) {
    const fileInput = root.querySelector("[data-file-input]");
    const selectedFiles = root.querySelector("[data-selected-files]");
    const uploadStatus = root.querySelector("[data-upload-status]");
    const submitButton = root.querySelector("[data-submit-button]");
    const sourceInput = root.querySelector("[data-source-input]");

    const describeSelection = () => {
      if (!selectedFiles) return;
      const files = Array.from(fileInput.files);
      if (!files.length) {
        selectedFiles.replaceChildren(
          makeElement("p", "cb-selected-files__empty", "No files chosen — a recipe link on its own is fine."),
        );
        return;
      }
      const list = document.createElement("ul");
      files.forEach((file) => {
        const item = document.createElement("li");
        item.append(
          makeElement("span", "cb-selected-files__kind", isPdf(file) ? "PDF" : "Photo"),
          makeElement("span", "cb-selected-files__name", file.name),
          makeElement("span", "cb-selected-files__size", formatBytes(file.size)),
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

    const selectionProblem = () => {
      const files = Array.from(fileInput.files);
      const source = sourceInput ? sourceInput.value.trim() : "";
      if (!files.length && !source) {
        return "Attach at least one photo or PDF, or paste a recipe link.";
      }
      if (files.length > MAX_FILES) {
        return `Attach no more than ${MAX_FILES} files.`;
      }
      const tooBig = files.find((file) =>
        isPdf(file) ? file.size > DOCUMENT_LIMIT : file.size > IMAGE_LIMIT,
      );
      if (tooBig) {
        return isPdf(tooBig)
          ? `${tooBig.name} is larger than the 25 MB PDF limit.`
          : `${tooBig.name} is larger than the 15 MB image limit.`;
      }
      if (files.reduce((total, file) => total + file.size, 0) > BATCH_LIMIT) {
        return "The selected files must total 90 MB or less.";
      }
      return "";
    };

    fileInput.addEventListener("change", describeSelection);
    if (sourceInput) {
      sourceInput.addEventListener("input", () => setStatus(uploadStatus, ""));
    }

    uploadForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      const problem = selectionProblem();
      if (problem) {
        setStatus(uploadStatus, problem, "error");
        return;
      }
      submitButton.disabled = true;
      setStatus(uploadStatus, "Uploading and checking your files…");
      try {
        const response = await request("/api/submissions", {
          method: "POST",
          body: new FormData(uploadForm),
        });
        if (!response.ok) {
          setStatus(uploadStatus, await errorMessage(response), "error");
          return;
        }
        const submission = await response.json();
        uploadForm.reset();
        describeSelection();
        const count = submission.files.length;
        setStatus(
          uploadStatus,
          count
            ? `Thank you — ${count} file${count === 1 ? "" : "s"} sent for review.`
            : "Thank you — your recipe link was sent for review.",
          "success",
        );
      } catch {
        setStatus(uploadStatus, "The upload failed. Check your connection and try again.", "error");
      } finally {
        submitButton.disabled = false;
      }
    });

    describeSelection();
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

  function showAccessRequired(message = "Cloudflare Access authentication is required.") {
    if (!authPanel || !privatePanel) return;
    authPanel.hidden = false;
    privatePanel.hidden = true;
    setStatus(authStatus, message, "error");
  }

  function showPrivatePanel(email = "") {
    if (!authPanel || !privatePanel) return;
    authPanel.hidden = true;
    privatePanel.hidden = false;
    if (accessIdentity) {
      accessIdentity.textContent = email
        ? `Signed in with Cloudflare Access as ${email}`
        : "Signed in with Cloudflare Access";
    }
    loadQueue();
  }

  root.querySelectorAll("[data-retry-auth]").forEach((button) => {
    button.addEventListener("click", () => {
      window.location.reload();
    });
  });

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
        if (session.authenticated) showPrivatePanel(session.email);
        else showAccessRequired();
      })
      .catch(() => {
        showAccessRequired("The upload service is unavailable.");
      });
  }
})();
