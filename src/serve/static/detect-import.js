(function (root, factory) {
  "use strict";
  var api = factory();
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  } else {
    api.mount(root.document, root.fetch.bind(root), root.FormData, root.AbortController);
  }
})(typeof window !== "undefined" ? window : this, function () {
  "use strict";

  function mount(doc, fetchFile, FormDataType, AbortControllerType) {
    var form = doc.getElementById("detect-import-form");
    if (!form) { return; }
    var fileInput = doc.getElementById("detect-csv");
    var button = doc.getElementById("detect-new-csv");
    var panel = doc.getElementById("detect-import-preview");
    var status = doc.getElementById("detect-import-status");
    var slider = doc.getElementById("detect-sample-range");
    var number = doc.getElementById("detect-sample-size");
    var summary = doc.getElementById("detect-sample-summary");
    var population = 0;
    var generation = 0;
    var controller = null;
    var pending = false;

    function format(value) { return value.toLocaleString(); }

    function selection() {
      var count = Number(number.value);
      var valid = number.value.trim() !== "" && Number.isInteger(count) && count >= 1 && count <= population;
      button.disabled = pending || !valid;
      if (!valid) {
        summary.textContent = "Choose a whole number from 1 to " + format(population) + ".";
        return false;
      }
      slider.value = String(count);
      slider.setAttribute("aria-valuetext", format(count) + " of " + format(population) + " repositories");
      if (count === population) {
        summary.textContent = "Scan all " + format(population) + " usable repositories.";
        button.textContent = "Import all " + format(count) + " and continue";
      } else {
        var ratio = 100 * count / population;
        var percent = ratio < 0.1 ? "<0.1" : ratio.toLocaleString(undefined, { maximumFractionDigits: 1 });
        summary.textContent = "Random sample: " + format(count) + " of " + format(population) + " repositories (" + percent + "%).";
        button.textContent = "Import random sample of " + format(count) + " and continue";
      }
      return true;
    }

    async function preview() {
      generation += 1;
      var current = generation;
      if (controller) { controller.abort(); }
      controller = AbortControllerType ? new AbortControllerType() : null;
      population = 0;
      panel.hidden = true;
      slider.disabled = true;
      number.disabled = true;
      button.textContent = "Import and continue";
      status.textContent = "";
      var file = fileInput.files && fileInput.files[0];
      if (!file) {
        pending = false;
        form.setAttribute("aria-busy", "false");
        button.disabled = false;
        return;
      }
      pending = true;
      button.disabled = true;
      form.setAttribute("aria-busy", "true");
      status.textContent = "Counting records in " + file.name + "…";
      var body = new FormDataType();
      body.append("import_file", file);
      body.append("csrf", form.querySelector('[name="csrf"]').value);
      try {
        var response = await fetchFile("/api/detections/import/preview", {
          method: "POST", body: body, credentials: "same-origin",
          signal: controller ? controller.signal : undefined
        });
        var result = await response.json();
        if (current !== generation) { return; }
        if (!response.ok) { throw new Error(result.error || "Could not read this file."); }
        if (!Number.isInteger(result.usable_records) || result.usable_records < 1) {
          throw new Error("No usable repositories were found in this file.");
        }
        population = result.usable_records;
        doc.getElementById("detect-import-total").textContent = format(result.total_records);
        doc.getElementById("detect-import-usable").textContent = format(population);
        doc.getElementById("detect-import-skipped").textContent = format(result.skipped_records);
        doc.getElementById("detect-sample-maximum").textContent = format(population) + " repositories";
        slider.max = number.max = String(population);
        slider.value = number.value = String(population);
        slider.disabled = number.disabled = false;
        panel.hidden = false;
        pending = false;
        form.setAttribute("aria-busy", "false");
        status.textContent = format(result.total_records) + " data records counted. Choose your scan size below.";
        selection();
      } catch (error) {
        if (current !== generation) { return; }
        pending = false;
        form.setAttribute("aria-busy", "false");
        status.textContent = error.message || "Could not count this file. Please choose it again.";
        button.disabled = true;
      }
    }

    slider.addEventListener("input", function () { number.value = slider.value; selection(); });
    number.addEventListener("input", selection);
    fileInput.addEventListener("change", preview);
    form.addEventListener("submit", function (event) {
      if (pending || (fileInput.files.length && (!population || !selection()))) {
        event.preventDefault();
      } else if (population) {
        number.value = slider.value;
      }
    });
    if (fileInput.files && fileInput.files.length) { preview(); }
  }

  return { mount: mount };
});
