import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import "./features/remote/remote.css";
import { RemoteWorkspace } from "./features/remote/RemoteWorkspace";

const root = document.getElementById("app-root");
if (!root) throw new Error("Missing #app-root mount point");

createRoot(root).render(
  <StrictMode>
    <RemoteWorkspace />
  </StrictMode>,
);
