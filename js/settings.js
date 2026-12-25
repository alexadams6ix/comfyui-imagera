import { app } from "../../scripts/app.js";

// The key is kept in your ComfyUI user folder. It never stands in a node, so a shared workflow or picture never carries it.
app.registerExtension({
  name: "imagera.settings",
  settings: [
    {
      id: "Imagera.Account.APIKey",
      category: ["Imagera", "Account", "APIKey"],
      name: "API key",
      tooltip: "Kept on this computer, never in a workflow. Make one at platform.imagera.ai/keys. IMAGERA_API_KEY, when set, comes first.",
      type: "text",
      attrs: { type: "password", autocomplete: "off", placeholder: "ima_sk_…" },
      defaultValue: "",
    },
  ],
});
