import path from "node:path"

const domainRoots = /^(?:api|app|context|layouts|pages)(?:\/|$)|^components\/common(?:\/|$)/
const networkNames = new Set(["fetch", "XMLHttpRequest", "WebSocket", "EventSource"])
const palette = /^(?:black|white|(?:slate|gray|zinc|neutral|stone|red|orange|amber|yellow|lime|green|emerald|teal|cyan|sky|blue|indigo|violet|purple|fuchsia|pink|rose)-\d{2,3})(?:\/.*)?$/
const rawColor = /^(?:#[\da-f]{3,8}\b|(?:rgb|hsl|hwb|lab|lch|oklab|oklch|color)\()/i
const colorUtility = /^(?:bg|text|border(?:-[trblxyse])?|divide|ring(?:-offset)?|outline|decoration|fill|stroke|shadow|accent|caret)-(.+)$/
const colorProperties = /^(?:color|background|backgroundColor|border(?:Top|Right|Bottom|Left)?Color|outlineColor|textDecorationColor|fill|stroke|caretColor|accentColor)$/

function sourcePath(source, filename) {
  if (typeof source !== "string") return ""
  if (source.startsWith("@/")) return source.slice(2)
  if (!source.startsWith(".")) return ""
  const resolved = path.resolve(path.dirname(filename), source).replaceAll("\\", "/")
  return resolved.slice(resolved.lastIndexOf("/src/") + 5)
}

function memberName(node) {
  return node.computed ? node.property.value : node.property.name
}

function globalNetworkName(node) {
  if (node.type === "Identifier") return node.name
  if (node.type === "MemberExpression" && ["window", "globalThis", "self"].includes(node.object.name)) {
    return memberName(node)
  }
  return undefined
}

function attributes(node) {
  return node.attributes.filter(attribute => attribute.type === "JSXAttribute")
}

function attributeValue(attribute) {
  const value = attribute?.value
  return value?.type === "JSXExpressionContainer" ? value.expression : value
}

function hasName(node) {
  return attributes(node).some(attribute => {
    if (!["aria-label", "aria-labelledby"].includes(attribute.name.name)) return false
    const value = attributeValue(attribute)
    if (!value) return false
    if (value.type === "Literal") return typeof value.value === "string" && value.value.trim().length > 0
    if (value.type === "Identifier" && value.name === "undefined") return false
    return true
  })
}

function hasText(node) {
  if (node.type === "JSXText") return node.value.trim().length > 0
  if (node.type === "JSXExpressionContainer") {
    if (node.expression.type === "JSXEmptyExpression") return false
    if (node.expression.type === "Literal") return typeof node.expression.value === "string" && node.expression.value.trim().length > 0
    if (["JSXElement", "JSXFragment"].includes(node.expression.type)) return hasText(node.expression)
    if (node.expression.type === "ConditionalExpression") {
      return hasText({ type: "JSXExpressionContainer", expression: node.expression.consequent }) && hasText({ type: "JSXExpressionContainer", expression: node.expression.alternate })
    }
    if (node.expression.type === "LogicalExpression") return false
    return !["undefined", "null", "false", "true"].includes(node.expression.name)
  }
  if (node.type !== "JSXElement" && node.type !== "JSXFragment") return false
  if (node.type === "JSXElement" && attributes(node.openingElement).some(attribute => attribute.name.name === "aria-hidden" && [true, "true"].includes(attributeValue(attribute)?.value))) return false
  return node.children.some(hasText)
}

// Colons inside arbitrary variants/values are not Tailwind variant separators.
function utilityParts(token) {
  const parts = []
  let depth = 0
  let start = 0
  for (let index = 0; index < token.length; index++) {
    if (token[index] === "[") depth++
    if (token[index] === "]") depth--
    if (token[index] === ":" && depth === 0) {
      parts.push(token.slice(start, index))
      start = index + 1
    }
  }
  parts.push(token.slice(start).replace(/^!|!$/g, ""))
  return parts
}

function nonSemanticColor(token) {
  const parts = utilityParts(token)
  const utility = parts.at(-1)
  const match = colorUtility.exec(utility)
  if (!match) return false
  const value = match[1]
  if (/^\[(?:url\(|(?:length|image|position):)/.test(value)) return false
  if (/^(?:bg-(?:none|cover|contain|center|fixed|local|scroll)|text-(?:left|center|right|justify|start|end|wrap|nowrap|balance|pretty|ellipsis|clip)|shadow-(?:none|inner|[2-9]?xl|sm|md|lg)|border-(?:solid|dashed|dotted|double|hidden|none)|ring-inset)$/.test(utility)) return false
  if (parts.slice(0, -1).includes("dark") && !/^(?:xs|sm|base|lg|xl|[2-9]xl|\d+|\[\d+(?:px|rem|em)\])$/.test(value)) return true
  if (palette.test(value)) return true
  if (!value.startsWith("[")) return false
  return rawColor.test(value.slice(1).replace(/^color:/, "")) || /^\[(?:red|blue|green|black|white|yellow|orange|purple|pink)\]/.test(value)
}

const uiBoundary = {
  meta: {
    type: "problem",
    schema: [],
    messages: {
      domain: "UI primitives must not depend on application modules; pass data and callbacks as props.",
      network: "UI primitives must not initiate network requests; pass data and callbacks as props."
    }
  },
  create(context) {
    function checkSource(node, source) {
      if (domainRoots.test(sourcePath(source, context.filename))) context.report({ node, messageId: "domain" })
    }
    function checkNetwork(node) {
      if (!networkNames.has(globalNetworkName(node.callee))) return
      const root = node.callee.type === "Identifier" ? node.callee.name : node.callee.object.name
      for (let scope = context.sourceCode.getScope(node); scope; scope = scope.upper) {
        if (scope.set.get(root)?.defs.length) return
      }
      context.report({ node, messageId: "network" })
    }
    return {
      ImportDeclaration: node => checkSource(node, node.source.value),
      ExportNamedDeclaration: node => checkSource(node, node.source?.value),
      ExportAllDeclaration: node => checkSource(node, node.source.value),
      ImportExpression: node => checkSource(node, node.source.value),
      TSImportType: node => checkSource(node, node.argument?.value ?? node.argument?.literal?.value),
      CallExpression(node) {
        if (node.callee.name === "require") checkSource(node, node.arguments[0]?.value)
        checkNetwork(node)
      },
      NewExpression: checkNetwork
    }
  }
}

const semanticColors = {
  meta: {
    type: "problem",
    schema: [],
    messages: { token: "Use a semantic theme color instead of '{{value}}'; define theme variants in styles/index.css or UI primitives." }
  },
  create(context) {
    function check(node, value) {
      if (typeof value !== "string") return
      for (const token of value.split(/\s+/)) {
        if (nonSemanticColor(token)) context.report({ node, messageId: "token", data: { value: token } })
      }
      const parent = node.parent
      if (parent?.type === "Property" && parent.value === node && colorProperties.test(parent.key.name ?? parent.key.value) && rawColor.test(value)) {
        context.report({ node, messageId: "token", data: { value } })
      }
    }
    return {
      Literal: node => check(node, node.value),
      TemplateLiteral: node => {
        if (node.expressions.length === 0) check(node, node.quasis[0].value.cooked)
      },
      TemplateElement: node => {
        if (node.parent.expressions.length > 0) check(node, node.value.cooked)
      }
    }
  }
}

const iconButtonName = {
  meta: {
    type: "problem",
    schema: [],
    messages: { name: "An icon Button needs aria-label, aria-labelledby, or accessible text. Tooltip text alone does not name it." }
  },
  create(context) {
    const buttonNames = new Set()
    const namespaces = new Set()
    const iconNames = new Set()
    const iconNamespaces = new Set()

    function onlyIcons(children) {
      const visible = children.filter(child => !(child.type === "JSXText" && !child.value.trim()) && !(child.type === "JSXExpressionContainer" && child.expression.type === "JSXEmptyExpression"))
      return visible.length > 0 && visible.every(isIcon)
    }

    function isIcon(node) {
      if (node.type === "JSXExpressionContainer") return isIcon(node.expression)
      if (node.type === "ConditionalExpression") return isIcon(node.consequent) && isIcon(node.alternate)
      if (node.type === "LogicalExpression" && node.operator === "&&") return isIcon(node.right)
      if (node.type === "JSXFragment") return onlyIcons(node.children)
      if (node.type !== "JSXElement") return false
      const name = node.openingElement.name
      if (name.name === "svg" || iconNames.has(name.name)) return true
      if (name.type === "JSXMemberExpression" && iconNamespaces.has(name.object.name)) return true
      return name.type === "JSXIdentifier" && /^[a-z]/.test(name.name) && onlyIcons(node.children)
    }

    return {
      ImportDeclaration(node) {
        if (node.source.value === "lucide-react") {
          for (const specifier of node.specifiers) {
            if (specifier.type === "ImportNamespaceSpecifier") iconNamespaces.add(specifier.local.name)
            else iconNames.add(specifier.local.name)
          }
          return
        }
        if (!/components\/ui\/button(?:\.[jt]sx?)?$/.test(sourcePath(node.source.value, context.filename))) return
        for (const specifier of node.specifiers) {
          if (specifier.imported?.name === "Button") buttonNames.add(specifier.local.name)
          if (specifier.type === "ImportNamespaceSpecifier") namespaces.add(specifier.local.name)
        }
      },
      JSXOpeningElement(node) {
        if (!buttonNames.has(node.name.name) && !(node.name.type === "JSXMemberExpression" && namespaces.has(node.name.object.name) && node.name.property.name === "Button")) return
        const size = attributeValue(attributes(node).find(attribute => attribute.name.name === "size"))
        if (hasName(node) || node.parent.children.some(hasText)) return
        let children = node.parent.children
        // Base UI merges the owner's props and children into its render element.
        const container = node.parent.parent
        const render = container?.parent
        if (container?.type === "JSXExpressionContainer" && render?.type === "JSXAttribute" && render.name.name === "render") {
          const owner = render.parent
          if (hasName(owner) || owner.parent.children.some(hasText)) return
          children = owner.parent.children
        }
        if (!(size?.type === "Literal" && /^icon(?:-|$)/.test(size.value)) && !onlyIcons(children)) return
        context.report({ node, messageId: "name" })
      }
    }
  }
}

export default {
  rules: {
    "ui-boundary": uiBoundary,
    "semantic-colors": semanticColors,
    "icon-button-name": iconButtonName
  }
}
