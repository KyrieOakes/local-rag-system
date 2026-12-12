import { useEffect, useState } from "react";
import { loadWorkspace } from "../api";

// An upload or deletion replaces the document array. Never keep showing
// cards from the previous version while the new index is being loaded.
export default function useCatalogue(documents, enabled) {
  const [loaded, setLoaded] = useState(null);
  const { items, pending, failed } = documents;
  useEffect(() => {
    if (pending || failed || !enabled) return;
    const controller = new AbortController();
    const { signal } = controller;
    loadWorkspace(signal).then(data => {
      if (!signal.aborted) setLoaded({ items, ...data });
    }).catch(() => {
      if (!signal.aborted) setLoaded({ items, error: true });
    });
    return () => controller.abort();
  }, [items, pending, failed, enabled]);
  if (failed) return { error: true };
  if (pending || loaded?.items !== items) return { loading: true };
  return loaded;
}
