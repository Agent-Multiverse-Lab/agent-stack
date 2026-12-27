import { useMemo } from "react";

// Parse in an inert template, so even the initial parse cannot fetch remote assets.
// Keep static layout and styling. Strip navigation, embedded documents and active content.
const STATIC_ELEMENTS = new Set((
  "a abbr address article aside b bdi bdo blockquote br caption cite code col colgroup " +
  "dd del details dfn div dl dt em figcaption figure footer h1 h2 h3 h4 h5 h6 header hgroup " +
  "hr i ins kbd li main mark nav ol p pre q rp rt ruby s samp section small span strong " +
  "style sub summary sup table tbody td tfoot th thead time tr u ul var wbr"
).split(" "));
const STATIC_ATTRIBUTES = new Set("class colspan dir id lang open rowspan scope start style title".split(" "));

function staticDocument(content: string) {
  const template = document.createElement("template");
  template.innerHTML = content;
  for (const node of template.content.querySelectorAll("*")) {
    if (node.namespaceURI !== "http://www.w3.org/1999/xhtml" || !STATIC_ELEMENTS.has(node.localName)) {
      node.remove();
      continue;
    }
    for (const attribute of node.getAttributeNames()) {
      if (!STATIC_ATTRIBUTES.has(attribute)) node.removeAttribute(attribute);
    }
  }

  // Styles may contain @import and url(). Block all requests inside the opaque sandbox.
  return `<!doctype html><meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"><meta name="color-scheme" content="light dark">${template.innerHTML}`;
}

export function WorkspaceHtmlPreview({ name, content }: { name: string; content: string }) {
  const srcDoc = useMemo(() => staticDocument(content), [content]);
  return <iframe title={name} sandbox="" referrerPolicy="no-referrer" srcDoc={srcDoc} className="min-h-56 w-full flex-1 border-0" />;
}
