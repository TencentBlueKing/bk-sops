// CodeBuddy can exit successfully with empty stdout after an HTTP error.
// Observe only status codes. Never serialize request URLs, headers or bodies.
const diagnostics = require("node:diagnostics_channel");
const fs = require("node:fs");

function recordStatus({ request, response }) {
    const path = request?.path?.split("?", 1)[0];
    const status = response?.statusCode;
    if (!/\/(messages|completions|responses)\/?$/.test(path)) return;
    if (Number.isInteger(status) && status >= 400 && status < 600) {
        fs.writeSync(2, "\nAI_REVIEW_HTTP=" + status + "\n");
    }
}

diagnostics.subscribe("undici:request:headers", recordStatus);
diagnostics.subscribe("http.client.response.finish", recordStatus);
