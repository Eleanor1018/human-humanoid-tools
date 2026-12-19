import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import { RemoteWorkspace } from "./features/remote/RemoteWorkspace";
import "./styles.css";

const root = document.getElementById("app-root");
if (!root) throw new Error("Missing #app-root mount point");

createRoot(root).render(
  <StrictMode>
    <RemoteWorkspace />
  </StrictMode>,
);
