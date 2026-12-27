import { createRoot } from "react-dom/client";
import { createBrowserRouter } from "react-router";
import { RouterProvider } from "react-router/dom";
import { ThemeProvider } from "next-themes";

import App from "@/app/App";
import { AuthProvider } from "@/context/AuthContext";
import { ModelProvider } from "@/context/ModelContext";
import "@/i18n";
import "@/styles/index.css";

const router = createBrowserRouter([
  {
    path: "*",
    element: (
      <AuthProvider>
        <ModelProvider>
          <App />
        </ModelProvider>
      </AuthProvider>
    ),
  },
]);

createRoot(document.getElementById("app")!).render(
  <ThemeProvider attribute="class" defaultTheme="light" storageKey="am-theme">
    <RouterProvider router={router} />
  </ThemeProvider>,
);
