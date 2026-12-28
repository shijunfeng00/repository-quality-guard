'use strict';

const fs = require('fs');
const crypto = require('crypto');
const parserSha256 = crypto.createHash('sha256').update(fs.readFileSync(__filename)).digest('hex');
const path = require('path');
const dependencyRoot = process.env.RQG_NODE_MODULES;
if (!dependencyRoot) throw new Error('RQG_NODE_MODULES is required');
const typescriptEntry = path.resolve(dependencyRoot, 'typescript', 'lib', 'typescript.js');
const postcssEntry = path.resolve(dependencyRoot, 'postcss', 'lib', 'postcss.js');
const ts = require(typescriptEntry);
const postcss = require(postcssEntry);
const dependencyLock = JSON.parse(fs.readFileSync(
  path.resolve(__dirname, '..', 'dependencies.lock.json'), 'utf8'));
if (ts.version !== dependencyLock.node.typescript) {
  throw new Error(`TypeScript version mismatch: expected ${dependencyLock.node.typescript}, got ${ts.version}`);
}
const postcssPackage = JSON.parse(fs.readFileSync(
  path.resolve(dependencyRoot, 'postcss', 'package.json'), 'utf8'));
const ASSIGNMENT_OPERATOR_KINDS = new Set([
  ts.SyntaxKind.EqualsToken, ts.SyntaxKind.PlusEqualsToken,
  ts.SyntaxKind.MinusEqualsToken, ts.SyntaxKind.AsteriskEqualsToken,
  ts.SyntaxKind.AsteriskAsteriskEqualsToken, ts.SyntaxKind.SlashEqualsToken,
  ts.SyntaxKind.PercentEqualsToken, ts.SyntaxKind.AmpersandEqualsToken,
  ts.SyntaxKind.BarEqualsToken, ts.SyntaxKind.CaretEqualsToken,
  ts.SyntaxKind.LessThanLessThanEqualsToken,
  ts.SyntaxKind.GreaterThanGreaterThanEqualsToken,
  ts.SyntaxKind.GreaterThanGreaterThanGreaterThanEqualsToken,
  ts.SyntaxKind.AmpersandAmpersandEqualsToken,
  ts.SyntaxKind.BarBarEqualsToken, ts.SyntaxKind.QuestionQuestionEqualsToken
]);
if (postcssPackage.version !== dependencyLock.node.postcss) {
  throw new Error(`PostCSS version mismatch: expected ${dependencyLock.node.postcss}, got ${postcssPackage.version}`);
}
const nodeExecutable = fs.realpathSync(process.execPath);
const nodeExecutableSha256 = crypto.createHash('sha256').update(fs.readFileSync(nodeExecutable)).digest('hex');
const typescriptEntrySha256 = crypto.createHash('sha256').update(fs.readFileSync(typescriptEntry)).digest('hex');
const postcssEntrySha256 = crypto.createHash('sha256').update(fs.readFileSync(postcssEntry)).digest('hex');

function readInput() {
  const raw = fs.readFileSync(0, 'utf8');
  const value = JSON.parse(raw || '[]');
  if (Array.isArray(value)) return {snapshots: [value], single: true};
  if (!value || !Array.isArray(value.snapshots) || !value.snapshots.every(Array.isArray)) {
    throw new Error('multilang parser input must be an array or a snapshot batch');
  }
  return {snapshots: value.snapshots, single: false};
}

function nodeName(node, sf, checker) {
  if (node.name && typeof node.name.getText === 'function') return node.name.getText(sf);
  const p = node.parent;
  if (p && ts.isVariableDeclaration(p) && p.name) return p.name.getText(sf);
  if (p && ts.isPropertyAssignment(p) && p.name) return p.name.getText(sf);
  if (p && ts.isCallExpression(p) && p.arguments[0] === node &&
      p.parent && ts.isVariableDeclaration(p.parent) &&
      ts.isIdentifier(p.parent.name) && reactUseCallbackBody(p, checker) === node) {
    return p.parent.name.text;
  }
  return `<anonymous@${sf.getLineAndCharacterOfPosition(node.getStart(sf)).line + 1}>`;
}

function isFunctionLike(node) {
  return ts.isFunctionDeclaration(node) || ts.isFunctionExpression(node) ||
    ts.isArrowFunction(node) || ts.isMethodDeclaration(node) ||
    ts.isGetAccessorDeclaration(node) || ts.isSetAccessorDeclaration(node);
}


function scopeKey(node, sf, checker) {
  let current = node.parent;
  while (current) {
    if (isFunctionLike(current)) {
      const name = nodeName(current, sf, checker);
      const line = sf.getLineAndCharacterOfPosition(current.getStart(sf)).line + 1;
      return `function:${name}@${line}`;
    }
    if (ts.isClassDeclaration(current) || ts.isClassExpression(current)) {
      const name = current.name ? current.name.getText(sf) : '<anonymous-class>';
      const line = sf.getLineAndCharacterOfPosition(current.getStart(sf)).line + 1;
      return `class:${name}@${line}`;
    }
    if (ts.isObjectLiteralExpression(current)) {
      const parent = current.parent;
      let name = '<object>';
      if (parent && ts.isVariableDeclaration(parent) && parent.name) name = parent.name.getText(sf);
      else if (parent && ts.isPropertyAssignment(parent) && parent.name) name = parent.name.getText(sf);
      const line = sf.getLineAndCharacterOfPosition(current.getStart(sf)).line + 1;
      return `object:${name}@${line}`;
    }
    current = current.parent;
  }
  return 'source-file';
}
// The topology owner and the binding used to detect duplicate implementations
// can differ. In particular, a block does not introduce a new function owner.
function implementationBinding(node, sf, checker, name) {
  let declaration = node;
  if (ts.isFunctionExpression(node) || ts.isArrowFunction(node)) {
    const parent = node.parent;
    const assigned = ts.isCallExpression(parent) && reactUseCallbackBody(parent, checker) === node
      ? parent.parent : parent;
    if (ts.isVariableDeclaration(assigned) || ts.isPropertyAssignment(assigned)) {
      declaration = assigned;
      name = assigned.name.getText(sf);
    } else {
      // A named function expression binds its own name only inside itself.
      return {scope: `expression@${node.getStart(sf)}`, name};
    }
  }
  const lexical = ts.isFunctionDeclaration(declaration) ||
    (ts.isVariableDeclaration(declaration) && ts.isBlockOrCatchScoped(declaration));
  const container = lexical ? ts.getEnclosingBlockScopeContainer(declaration)
    : ts.getEnclosingContainer(declaration);
  if (ts.isSourceFile(container)) return {scope: 'source-file', name};
  const position = sf.getLineAndCharacterOfPosition(container.getStart(sf));
  const side = ts.isClassLike(container) && (ts.getCombinedModifierFlags(declaration) & ts.ModifierFlags.Static)
    ? '.static' : '';
  const scope = `${ts.SyntaxKind[container.kind]}${side}@${position.line + 1}:${position.character + 1}`;
  return {scope, name};
}

function callableKind(node) {
  return ts.isMethodDeclaration(node) || ts.isGetAccessorDeclaration(node) ||
    ts.isSetAccessorDeclaration(node) ? 'method' : 'function';
}

function callName(expr, sf) {
  if (ts.isIdentifier(expr)) return expr.text;
  if (ts.isPropertyAccessExpression(expr)) return expr.name.text;
  if (ts.isElementAccessExpression(expr)) {
    const a = expr.argumentExpression;
    if (a && (ts.isStringLiteral(a) || ts.isNumericLiteral(a))) return String(a.text);
  }
  const text = expr.getText(sf);
  return text.length <= 120 ? text : text.slice(0, 120);
}

function hasFunctionLikeDescendant(node) {
  let found = false;
  function walk(n) {
    if (found) return;
    if (n !== node && isFunctionLike(n)) { found = true; return; }
    ts.forEachChild(n, walk);
  }
  walk(node);
  return found;
}

function simpleCallable(expr) {
  if (ts.isIdentifier(expr)) return true;
  if (!ts.isPropertyAccessExpression(expr)) return false;
  let current = expr.expression;
  while (ts.isPropertyAccessExpression(current)) current = current.expression;
  return ts.isIdentifier(current) || current.kind === ts.SyntaxKind.ThisKeyword;
}

function simpleWrapperArgument(expr) {
  const current = unwrap(expr);
  if (!current) return false;
  if (ts.isIdentifier(current) || current.kind === ts.SyntaxKind.ThisKeyword ||
      ts.isStringLiteral(current) || ts.isNumericLiteral(current) ||
      current.kind === ts.SyntaxKind.TrueKeyword || current.kind === ts.SyntaxKind.FalseKeyword ||
      current.kind === ts.SyntaxKind.NullKeyword) return true;
  if (ts.isSpreadElement(current)) return simpleWrapperArgument(current.expression);
  return false;
}

function wrapperTarget(node, sf) {
  if (!node.body) return '';
  let expression = node.body;
  if (ts.isBlock(expression)) {
    if (expression.statements.length !== 1) return '';
    const statement = expression.statements[0];
    if (!ts.isReturnStatement(statement) && !ts.isExpressionStatement(statement)) return '';
    expression = statement.expression;
  }
  if (!expression || !ts.isCallExpression(expression)) return '';
  if (!simpleCallable(expression.expression)) return '';
  if (expression.arguments.some(hasFunctionLikeDescendant)) return '';
  if (!expression.arguments.every(simpleWrapperArgument)) return '';
  return callName(expression.expression, sf);
}

function normalizedShape(root) {
  const parts = [];
  function walk(n) {
    let tag = ts.SyntaxKind[n.kind];
    switch (n.kind) {
      case ts.SyntaxKind.NumericLiteral:
        tag = 'NumericLiteral'; break;
      case ts.SyntaxKind.StringLiteral:
      case ts.SyntaxKind.NoSubstitutionTemplateLiteral:
        tag = 'StringLiteral'; break;
      case ts.SyntaxKind.TrueKeyword:
      case ts.SyntaxKind.FalseKeyword:
        tag = 'BooleanLiteral'; break;
      case ts.SyntaxKind.BinaryExpression:
        tag = `Binary:${ts.SyntaxKind[n.operatorToken.kind]}`; break;
      case ts.SyntaxKind.PrefixUnaryExpression:
      case ts.SyntaxKind.PostfixUnaryExpression:
        tag = `Unary:${n.operator}`; break;
      case ts.SyntaxKind.PropertyAccessExpression:
        tag = `Property:${n.name.text}`; break;
    }
    parts.push(tag);
    ts.forEachChild(n, walk);
  }
  walk(root);
  return parts.join(' ');
}

/*
 * Direct source excerpt from CodeGraph 1.6.2:
 * src/resolution/alias-binding.ts — escapeRegExp() and aliasTargetName().
 * Copyright (c) 2026 Colby Mchenry; MIT. Full notice: metadata/THIRD_PARTY_NOTICES.md.
 */
function escapeRegExp(s) {
  return s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

const BARE_ALIAS_RE = /^=\s*([A-Za-z_$][\w$]*)\s*(?:as\s+[\w.<>[\]]+\s*)?;?$/;

function aliasTargetName(signature, memberName) {
  if (!signature) return null;
  const initializer = signature.trim();

  if (memberName) {
    const key = escapeRegExp(memberName);
    const explicit = new RegExp(`[{,]\\s*${key}\\s*:\\s*([A-Za-z_$][\\w$]*)\\s*[,}]`).exec(initializer);
    if (explicit) return explicit[1];
    const shorthand = new RegExp(`[{,]\\s*(${key})\\s*[,}]`).exec(initializer);
    if (shorthand) return shorthand[1];
    return null;
  }

  const bare = BARE_ALIAS_RE.exec(initializer);
  return bare ? bare[1] : null;
}

function isConstVariableDeclaration(declaration) {
  return Boolean(declaration) && ts.isVariableDeclaration(declaration) &&
    ts.isIdentifier(declaration.name) &&
    ts.isVariableDeclarationList(declaration.parent) &&
    (declaration.parent.flags & ts.NodeFlags.Const) !== 0;
}

function objectLiteralAliasSymbol(declaration, checker, propertyFacts) {
  const object = declaration.parent;
  if (!ts.isObjectLiteralExpression(object)) return null;
  const variable = object.parent;
  if (!isConstVariableDeclaration(variable) || unwrap(variable.initializer) !== object) return null;

  // An exported object can be mutated by another module outside this snapshot.
  const statement = variable.parent.parent;
  if (ts.isVariableStatement(statement) &&
      (ts.getCombinedModifierFlags(statement) & ts.ModifierFlags.Export) !== 0) return null;

  const sf = object.getSourceFile();
  const memberName = ts.isShorthandPropertyAssignment(declaration)
    ? declaration.name.text : propertyName(declaration.name, sf);
  if (!memberName) return null;
  const matching = object.properties.filter(property =>
    property.name && propertyName(property.name, sf) === memberName);
  if (matching.length !== 1) return null;

  // A later spread can replace the property. Earlier spreads are overridden by
  // the explicit property and are safe for this source-bound candidate.
  const index = object.properties.indexOf(declaration);
  if (object.properties.slice(index + 1).some(ts.isSpreadAssignment)) return null;

  const variableSymbol = checker.getSymbolAtLocation(variable.name);
  if (!variableSymbol || propertyFacts.escaped.has(variableSymbol) ||
      propertyFacts.writes.get(variableSymbol)?.has(memberName)) return null;

  const targetName = aliasTargetName(`= ${object.getText(sf)}`, memberName);
  if (!targetName) return null;

  if (ts.isShorthandPropertyAssignment(declaration)) {
    const valueSymbol = checker.getShorthandAssignmentValueSymbol(declaration);
    return valueSymbol && valueSymbol.getName() === targetName
      ? {symbol: valueSymbol} : null;
  }

  if (!ts.isPropertyAssignment(declaration)) return null;
  const initializer = unwrap(declaration.initializer);
  if (!ts.isIdentifier(initializer) || initializer.text !== targetName) return null;
  return {expression: initializer};
}

function collectPropertyWrites(program, checker) {
  const facts = {writes: new Map(), escaped: new Set()};
  const objectVariable = symbol => {
    const declaration = symbol && symbol.valueDeclaration;
    return isConstVariableDeclaration(declaration) && declaration.initializer &&
      ts.isObjectLiteralExpression(unwrap(declaration.initializer));
  };
  const markWrite = (receiver, member) => {
    const symbol = ts.isIdentifier(receiver) ? checker.getSymbolAtLocation(receiver) : null;
    if (!symbol) return;
    let names = facts.writes.get(symbol);
    if (!names) {
      names = new Set();
      facts.writes.set(symbol, names);
    }
    names.add(member);
  };
  function visit(node) {
    if (ts.isIdentifier(node)) {
      const symbol = checker.getSymbolAtLocation(node);
      if (objectVariable(symbol) && node !== symbol.valueDeclaration.name) {
        const parent = node.parent;
        if (ts.isPropertyAccessExpression(parent) && parent.expression === node) {
          // A direct member read/call is the only non-escaping object use.
        } else if (ts.isElementAccessExpression(parent) && parent.expression === node &&
            parent.argumentExpression && ts.isStringLiteralLike(parent.argumentExpression)) {
          // A literal-key member read is equally precise; dynamic keys escape below.
        } else {
          facts.escaped.add(symbol);
        }
      }
    }
    const mark = expression => {
      if (ts.isPropertyAccessExpression(expression) && ts.isIdentifier(expression.expression)) {
        markWrite(expression.expression, expression.name.text);
      } else if (ts.isElementAccessExpression(expression) && ts.isIdentifier(expression.expression) &&
          expression.argumentExpression && ts.isStringLiteralLike(expression.argumentExpression)) {
        markWrite(expression.expression, expression.argumentExpression.text);
      }
    };
    if (ts.isBinaryExpression(node) &&
        node.operatorToken.kind >= ts.SyntaxKind.FirstAssignment &&
        node.operatorToken.kind <= ts.SyntaxKind.LastAssignment) {
      mark(node.left);
    } else if ((ts.isPrefixUnaryExpression(node) || ts.isPostfixUnaryExpression(node)) &&
        (node.operator === ts.SyntaxKind.PlusPlusToken ||
         node.operator === ts.SyntaxKind.MinusMinusToken)) {
      mark(node.operand);
    } else if (ts.isDeleteExpression(node)) {
      mark(node.expression);
    }
    ts.forEachChild(node, visit);
  }
  for (const sourceFile of program.getSourceFiles()) {
    if (!sourceFile.isDeclarationFile) visit(sourceFile);
  }
  return facts;
}

function implementationTarget(implementation, authoredName, filesByAbsolutePath) {
  const file = implementation.getSourceFile();
  const target = filesByAbsolutePath.get(path.posix.normalize(file.fileName));
  if (!target) return null;
  return {
    path: target.path,
    line: file.getLineAndCharacterOfPosition(implementation.getStart(file)).line + 1,
    column: file.getLineAndCharacterOfPosition(implementation.getStart(file)).character + 1,
    name: authoredName
  };
}

// React's imported useCallback returns its first function argument. The
// checker must bind the callee to an actual import from "react": same-name
// local functions, shadowed parameters and other libraries are not aliases.
function reactUseCallbackBody(call, checker) {
  if (!checker || !ts.isCallExpression(call) || call.arguments.length < 1 ||
      !isFunctionLike(call.arguments[0]) || !ts.isIdentifier(call.expression)) return null;
  const symbol = checker.getSymbolAtLocation(call.expression);
  if (!symbol || !symbol.declarations || symbol.declarations.length !== 1) return null;
  const declaration = symbol.declarations[0];
  if (!ts.isImportSpecifier(declaration) || declaration.isTypeOnly ||
      (declaration.propertyName || declaration.name).text !== 'useCallback') return null;
  const namedImports = declaration.parent;
  const importClause = namedImports && namedImports.parent;
  const imported = importClause && importClause.parent;
  if (!imported || !ts.isImportDeclaration(imported) ||
      importClause.isTypeOnly || !ts.isStringLiteral(imported.moduleSpecifier) ||
      imported.moduleSpecifier.text !== 'react') return null;
  return call.arguments[0];
}

function resolveConstVariableTarget(declaration, checker, filesByAbsolutePath, propertyFacts, seen) {
  if (!isConstVariableDeclaration(declaration) || !declaration.initializer) return null;
  const initializer = unwrap(declaration.initializer);
  if (ts.isArrowFunction(initializer) || ts.isFunctionExpression(initializer)) {
    return implementationTarget(initializer, declaration.name.text, filesByAbsolutePath);
  }
  const hookBody = reactUseCallbackBody(initializer, checker);
  if (hookBody) return implementationTarget(hookBody, declaration.name.text, filesByAbsolutePath);
  if (!ts.isIdentifier(initializer)) return null;
  const targetName = aliasTargetName(
    `= ${declaration.initializer.getText(declaration.getSourceFile())}`, null);
  if (!targetName || initializer.text !== targetName) return null;
  return referencedFunction(initializer, checker, filesByAbsolutePath, propertyFacts, seen);
}

function resolveObjectPropertyTarget(declaration, checker, filesByAbsolutePath, propertyFacts, seen) {
  const alias = objectLiteralAliasSymbol(declaration, checker, propertyFacts);
  if (!alias) return null;
  if (alias.symbol) {
    return referencedSymbolFunction(alias.symbol, checker, filesByAbsolutePath, propertyFacts, seen);
  }
  return alias.expression
    ? referencedFunction(alias.expression, checker, filesByAbsolutePath, propertyFacts, seen)
    : null;
}

// The TypeScript checker remains the authority for symbol identity and
// cross-module resolution. CodeGraph's aliasTargetName contributes only the
// syntax-level alias extraction; no project-wide same-name lookup is used.
function referencedSymbolFunction(symbol, checker, filesByAbsolutePath, propertyFacts, seen) {
  if (!symbol || seen.has(symbol)) return null;
  const original = symbol;
  if (symbol.flags & ts.SymbolFlags.Alias) symbol = checker.getAliasedSymbol(symbol);
  if (!symbol || seen.has(symbol)) return null;
  seen.add(original);
  seen.add(symbol);

  const declarations = symbol.declarations || [];
  const implementations = declarations.filter(node =>
    (ts.isFunctionDeclaration(node) || ts.isMethodDeclaration(node)) && node.body && node.name);
  if (implementations.length === 1 && declarations.every(node =>
      ts.isFunctionDeclaration(node) || ts.isMethodDeclaration(node))) {
    const implementation = implementations[0];
    return implementationTarget(
      implementation, implementation.name.getText(implementation.getSourceFile()), filesByAbsolutePath);
  }
  if (declarations.length !== 1) return null;

  const declaration = declarations[0];
  if (isConstVariableDeclaration(declaration)) {
    return resolveConstVariableTarget(declaration, checker, filesByAbsolutePath, propertyFacts, seen);
  }
  if (ts.isPropertyAssignment(declaration) || ts.isShorthandPropertyAssignment(declaration)) {
    return resolveObjectPropertyTarget(declaration, checker, filesByAbsolutePath, propertyFacts, seen);
  }
  return null;
}

// Only compiler-resolved authored functions are projected into the shared MAY
// call graph. Mutable aliases, dynamic properties and uncertain writes stay UNKNOWN.
function referencedFunction(expr, checker, filesByAbsolutePath, propertyFacts, seen = new Set()) {
  const expression = unwrap(expr);
  let lookup = expression;
  if (ts.isPropertyAccessExpression(expression)) {
    lookup = expression.name;
  } else if (!ts.isIdentifier(expression)) {
    return null;
  }
  const symbol = checker.getSymbolAtLocation(lookup);
  return referencedSymbolFunction(symbol, checker, filesByAbsolutePath, propertyFacts, seen);
}

const scriptWork = {programs: 0, source_parses: 0, source_reuses: 0, syntax_collections: 0, property_collections: 0, project_hits: 0, project_misses: 0};

function scriptProjection(item) {
  return item.graph_facts === false ? false : item.statistics_only === true ? 'statistics-v1' : true;
}

function createSnapshotPrograms(items, batchState) {
  const scripts = items.filter(item => item.language === 'javascript' || item.language === 'typescript');
  const byPath = new Map();
  for (const item of scripts) {
    const absolute = path.posix.normalize(path.posix.join('/__rqg_snapshot__', item.path));
    if (!absolute.startsWith('/__rqg_snapshot__/') || byPath.has(absolute)) {
      throw new Error('invalid or duplicate script path in snapshot');
    }
    byPath.set(absolute, item);
  }
  const configByPath = new Map();
  for (const item of items.filter(value => value.language === 'typescript-config')) {
    const absolute = path.posix.normalize(path.posix.join('/__rqg_snapshot__', item.path));
    if (!absolute.startsWith('/__rqg_snapshot__/') || configByPath.has(absolute)) {
      throw new Error('invalid or duplicate TypeScript config path in snapshot');
    }
    configByPath.set(absolute, item);
  }
  const existingDirectories = new Set(['/__rqg_snapshot__']);
  for (const filename of [...byPath.keys(), ...configByPath.keys()]) {
    let directory = path.posix.dirname(filename);
    while (directory.startsWith('/__rqg_snapshot__') && !existingDirectories.has(directory)) {
      existingDirectories.add(directory);
      directory = path.posix.dirname(directory);
    }
  }
  const sourcePaths = [...byPath.keys()];
  const filesystem = {
    useCaseSensitiveFileNames: true,
    getCurrentDirectory: () => '/__rqg_snapshot__',
    fileExists: filename => byPath.has(path.posix.normalize(filename)) ||
      configByPath.has(path.posix.normalize(filename)),
    readFile: filename => {
      const absolute = path.posix.normalize(filename);
      return byPath.get(absolute)?.source ?? configByPath.get(absolute)?.source;
    },
    directoryExists: directory => existingDirectories.has(path.posix.normalize(directory)),
    getDirectories: () => [],
    // Config parsing only consumes the options/inheritance graph. Source roots
    // are selected independently from the same immutable snapshot below.
    readDirectory: directory => {
      const prefix = path.posix.normalize(directory).replace(/\/$/, '') + '/';
      return sourcePaths.filter(filename => filename.startsWith(prefix));
    },
    realpath: filename => path.posix.normalize(filename)
  };
  function nearestConfig(sourcePath) {
    let directory = path.posix.dirname(sourcePath);
    while (directory.startsWith('/__rqg_snapshot__')) {
      const choices = ['tsconfig.json', 'jsconfig.json']
        .map(name => path.posix.join(directory, name)).filter(name => configByPath.has(name));
      if (choices.length > 1) throw new Error(`ambiguous TypeScript project config: ${directory}`);
      if (choices.length) return choices[0];
      if (directory === '/__rqg_snapshot__') break;
      directory = path.posix.dirname(directory);
    }
    return '';
  }
  const groups = new Map();
  for (const filename of sourcePaths) {
    const configPath = nearestConfig(filename);
    if (!groups.has(configPath)) groups.set(configPath, []);
    groups.get(configPath).push(filename);
  }
  const hash = value => crypto.createHash('sha256').update(value, 'utf8').digest('hex');
  function fingerprint(reads, roots) {
    const values = roots.map(filename => ['root', filename, hash(byPath.get(filename).source)]);
    for (const read of reads) {
      const args = read.arguments;
      if (read.operation === 'configExists') {
        values.push([read.operation, args, configByPath.has(args[0])]);
        continue;
      }
      if (read.operation === 'getSourceFile') {
        const item = byPath.get(path.posix.normalize(args[0]));
        values.push([read.operation, args, item ? hash(item.source) : null]);
        continue;
      }
      if (read.operation === 'propertyScope') {
        const result = read.result.map(filename => {
          const item = byPath.get(path.posix.normalize(filename));
          return [filename, item ? hash(item.source) : null];
        });
        values.push([read.operation, args, result]);
        continue;
      }
      if (typeof filesystem[read.operation] !== 'function') {
        throw new Error('unknown TypeScript readset operation');
      }
      const value = filesystem[read.operation](...args);
      const result = value === undefined ? null : read.operation === 'readFile' ? hash(value) : value;
      values.push([read.operation, args, result]);
    }
    return hash(JSON.stringify(values));
  }
  const contexts = new Map();
  contexts.readsets = [];
  contexts.groups = [];
  for (const [configPath, roots] of groups) {
    const directory = process.env.NODE_OPTIONS ? null : process.env.RQG_SCRIPT_PROJECT_CACHE;
    const projectKey = hash(JSON.stringify(['script-readset-project-v1', parserSha256,
      ts.version, typescriptEntrySha256, postcssEntrySha256, process.version,
      nodeExecutableSha256, configPath, roots,
      roots.map(filename => scriptProjection(byPath.get(filename)))]));
    const projectCache = directory ? {key: projectKey,
      filename: path.join(directory, `project-${projectKey}.json`)} : null;
    let saved = null;
    let reason = projectCache ? 'NO_CACHED_PROJECT' : 'PROJECT_CACHE_DISABLED';
    if (projectCache) {
      try {
        const candidate = readCssCache(projectCache.filename, projectKey);
        if (candidate) reason = 'PROJECT_READSET_OR_FACT_IDENTITY_CHANGED';
        if (candidate && Array.isArray(candidate.reads) &&
            candidate.fingerprint === fingerprint(candidate.reads, roots) &&
            candidate.facts && roots.every(filename =>
              Object.prototype.hasOwnProperty.call(candidate.facts, filename))) saved = candidate;
      } catch (error) {
        if (!(error instanceof SyntaxError || error instanceof TypeError)) throw error;
      }
    }
    if (saved) {
      scriptWork.project_hits++;
      const context = {cachedFacts: saved.facts};
      const readset = {configPath, roots, reads: saved.reads};
      contexts.readsets.push(readset);
      contexts.groups.push({context, readset, projectCache, saved: true, reason: 'PROJECT_READSET_REVALIDATED'});
      for (const filename of roots) contexts.set(filename, context);
      continue;
    }
    scriptWork.project_misses++;
    const reads = [];
    const projectFilesystem = {...filesystem};
    for (const method of ['fileExists', 'readFile', 'directoryExists', 'readDirectory', 'getDirectories', 'realpath']) {
      projectFilesystem[method] = (...args) => {
        const result = filesystem[method](...args);
        reads.push({operation: method, arguments: args, result: result === undefined ? null :
          method === 'readFile' ? crypto.createHash('sha256').update(result, 'utf8').digest('hex') : result});
        return result;
      };
    }
    // Selection probes are snapshot lookups too, including absent nearer configs.
    for (const root of roots) {
      let directory = path.posix.dirname(root);
      while (directory.startsWith('/__rqg_snapshot__')) {
        for (const name of ['tsconfig.json', 'jsconfig.json']) {
          const candidate = path.posix.join(directory, name);
          reads.push({operation: 'configExists', arguments: [candidate], result: configByPath.has(candidate)});
        }
        if (directory === '/__rqg_snapshot__' ||
            configByPath.has(path.posix.join(directory, 'tsconfig.json')) ||
            configByPath.has(path.posix.join(directory, 'jsconfig.json'))) break;
        directory = path.posix.dirname(directory);
      }
    }
    let convertedOptions = {};
    if (configPath) {
      const parsedConfig = ts.readConfigFile(configPath, projectFilesystem.readFile);
      if (parsedConfig.error) throw new Error(ts.flattenDiagnosticMessageText(
        parsedConfig.error.messageText, ' '));
      const parsed = ts.parseJsonConfigFileContent(
        parsedConfig.config, projectFilesystem, path.posix.dirname(configPath), undefined, configPath);
      // File discovery is snapshot-owned; TS18003 only indicates that the
      // compiler's project-glob selection had no input, not an option failure.
      const errors = parsed.errors.filter(error => error.code !== 18003);
      if (errors.length) throw new Error(errors.map(error =>
        ts.flattenDiagnosticMessageText(error.messageText, ' ')).join('; '));
      if (parsed.projectReferences?.length) {
        throw new Error('TypeScript project references require native project evidence');
      }
      convertedOptions = parsed.options;
    }
    const options = {
      ...convertedOptions, allowJs: true, noLib: true, noEmit: true,
      module: convertedOptions.module ?? ts.ModuleKind.NodeNext,
      moduleResolution: convertedOptions.moduleResolution ?? ts.ModuleResolutionKind.NodeNext,
      target: convertedOptions.target ?? ts.ScriptTarget.ESNext
    };
    const projectIdentity = JSON.stringify([configPath, roots, options]);
    const host = ts.createCompilerHost(options);
    Object.assign(host, projectFilesystem);
    host.useCaseSensitiveFileNames = () => true;
    // Existing module resolutions can change when previously missing files
    // appear; force TypeScript to resolve them again when reusing oldProgram.
    host.hasInvalidatedResolutions = () => true;
    host.getSourceFile = (filename, languageVersion, onError, shouldCreateNewSourceFile) => {
      const item = byPath.get(path.posix.normalize(filename));
      reads.push({operation: 'getSourceFile', arguments: [path.posix.normalize(filename)], result: Boolean(item)});
      if (!item) return undefined;
      const key = JSON.stringify([projectIdentity, filename, languageVersion, item.language,
        crypto.createHash('sha256').update(item.source, 'utf8').digest('hex')]);
      if (!shouldCreateNewSourceFile && batchState.sources.has(key)) {
        scriptWork.source_reuses++;
        return batchState.sources.get(key);
      }
      scriptWork.source_parses++;
      const source = ts.createSourceFile(filename, item.source, languageVersion, true,
        scriptKind(item.language, item.path));
      batchState.sources.set(key, source);
      return source;
    };
    scriptWork.programs++;
    const program = ts.createProgram({rootNames: roots, options, host,
      oldProgram: batchState.programs.get(projectIdentity)});
    batchState.programs.set(projectIdentity, program);
    const checker = program.getTypeChecker();
    scriptWork.property_collections++;
    const propertyFacts = collectPropertyWrites(program, checker);
    reads.push({operation: 'propertyScope', arguments: [], result: program.getSourceFiles().map(file => file.fileName)});
    const config = configByPath.get(configPath);
    const context = {
      program, checker, byPath, propertyFacts,
      configPath: config ? config.path : '',
      checkJs: Boolean(options.checkJs)
    };
    const readset = {configPath, roots, reads};
    contexts.readsets.push(readset);
    contexts.groups.push({context, readset, projectCache, saved: false, reason});
    for (const filename of roots) contexts.set(filename, context);
  }
  contexts.fingerprint = fingerprint;
  return contexts;
}

function sourceDirectives(statements) {
  const directives = [];
  for (const statement of statements) {
    if (!ts.isExpressionStatement(statement) || !ts.isStringLiteral(statement.expression)) break;
    directives.push(statement.expression.text);
  }
  return directives.filter(value => value === 'use client' || value === 'use server');
}

function routeHandlerCandidate(sourcePath, exportedNames) {
  // Framework-defined path and export contracts produce only route candidates,
  // never proof that Next.js is installed or an entrypoint is reachable.
  const sections = sourcePath.split('/');
  const filename = sections[sections.length - 1];
  const [stem, extension] = [filename.slice(0, filename.lastIndexOf('.')),
    filename.slice(filename.lastIndexOf('.') + 1)];
  if (!['ts', 'tsx', 'js', 'jsx'].includes(extension)) return false;
  const appSegment = sections.indexOf('app');
  if (appSegment !== -1 && appSegment < sections.length - 1) {
    if (stem === 'route' && ['js', 'ts'].includes(extension)) {
      return exportedNames.some(name =>
        ['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS'].includes(name));
    }
    if (stem === 'page' && ['js', 'jsx', 'tsx'].includes(extension)) {
      return exportedNames.includes('default');
    }
  }
  const pagesSegment = sections.indexOf('pages');
  return pagesSegment !== -1 && pagesSegment < sections.length - 1 &&
    !['_app', '_document', '_error'].includes(stem) &&
    exportedNames.includes('default');
}

function compilerExportNames(sf, checker, filesByAbsolutePath, propertyFacts) {
  const moduleSymbol = checker.getSymbolAtLocation(sf);
  const names = new Map();
  if (!moduleSymbol) return names;
  for (const exported of checker.getExportsOfModule(moduleSymbol)) {
    const original = (exported.flags & ts.SymbolFlags.Alias)
      ? checker.getAliasedSymbol(exported) : exported;
    if (!original) continue;
    for (const declaration of original.declarations || []) {
      const implementation = ts.isVariableDeclaration(declaration) && declaration.initializer &&
        isFunctionLike(declaration.initializer) ? declaration.initializer : declaration;
      let start;
      if (isFunctionLike(implementation)) {
        if (implementation.getSourceFile() !== sf) continue;
        start = implementation.getStart(sf);
      } else if (ts.isExportAssignment(declaration) && !declaration.isExportEquals &&
          isFunctionLike(unwrap(declaration.expression))) {
        start = unwrap(declaration.expression).getStart(sf);
      } else if ((ts.isExportAssignment(declaration) && !declaration.isExportEquals) ||
          (isConstVariableDeclaration(declaration) && declaration.initializer)) {
        // Next.js permits a local callable to be exported by its alias. Resolve
        // the actual declaration through TypeChecker, not by matching names.
        const expression = ts.isExportAssignment(declaration)
          ? declaration.expression : declaration.initializer;
        const target = referencedFunction(expression, checker, filesByAbsolutePath, propertyFacts);
        if (!target || path.posix.normalize(path.posix.join(
          '/__rqg_snapshot__', target.path)) !== sf.fileName) continue;
        start = sf.getPositionOfLineAndCharacter(target.line - 1, target.column - 1);
      } else {
        continue;
      }
      const existing = names.get(start) || [];
      existing.push(exported.getName());
      names.set(start, existing);
    }
  }
  return names;
}

// Traverse the compiler's resolved type graph. A callable containing any/unknown
// is not a fully type-resolved signature merely because its outer TypeFlags say
// Object; likewise unresolved type arguments must not certify a container.
// The bound is conservative: exhausting the graph budget produces UNKNOWN.
function signatureTypeIsUnresolved(type, declaration, checker, visited, budget) {
  if (!type || --budget.remaining < 0) return true;
  if (type.flags & (ts.TypeFlags.Any | ts.TypeFlags.Unknown | ts.TypeFlags.TypeParameter)) return true;
  if (visited.has(type)) return false;
  visited.add(type);
  if (type.isUnionOrIntersection && type.isUnionOrIntersection() &&
      type.types.some(item => signatureTypeIsUnresolved(item, declaration, checker, visited, budget))) return true;
  if (type.aliasTypeArguments && type.aliasTypeArguments.some(item =>
      signatureTypeIsUnresolved(item, declaration, checker, visited, budget))) return true;
  if (type.flags & ts.TypeFlags.Object && type.objectFlags & ts.ObjectFlags.Reference) {
    if (checker.getTypeArguments(type).some(item =>
        signatureTypeIsUnresolved(item, declaration, checker, visited, budget))) return true;
  }
  for (const signature of checker.getSignaturesOfType(type, ts.SignatureKind.Call)) {
    for (const parameter of signature.getParameters()) {
      if (signatureTypeIsUnresolved(checker.getTypeOfSymbolAtLocation(parameter, declaration),
          declaration, checker, visited, budget)) return true;
    }
    if (signatureTypeIsUnresolved(checker.getReturnTypeOfSignature(signature),
        declaration, checker, visited, budget)) return true;
  }
  return false;
}

// Array and tuple syntax require the standard Array/ReadonlyArray library
// contract. This snapshot deliberately uses noLib, so the checker may turn
// an authored T[] into an apparent '{}' instead of preserving its type.
function requiresUnavailableArrayContract(annotation) {
  if (!annotation) return false;
  let arraySyntax = false;
  function walk(node) {
    if (ts.isArrayTypeNode(node) || ts.isTupleTypeNode(node)) arraySyntax = true;
    ts.forEachChild(node, walk);
  }
  walk(annotation);
  return arraySyntax;
}

function apiDocumentation(node, checker) {
  const symbol = node.name ? checker.getSymbolAtLocation(node.name) : undefined;
  if (symbol) {
    const documented = ts.displayPartsToString(
      symbol.getDocumentationComment(checker)).trim();
    if (documented) return documented;
  }
  const comments = (node.jsDoc || []).map(item => {
    if (typeof item.comment === 'string') return item.comment;
    if (Array.isArray(item.comment)) return ts.displayPartsToString(item.comment);
    return '';
  }).filter(Boolean);
  return comments.join('\n').trim();
}

function compilerSignature(node, checker) {
  const signature = checker.getSignatureFromDeclaration(node);
  if (!signature) return {
    parameter_types: [], return_type: '', api_signature: '',
    type_capability: 'UNKNOWN',
    type_unknown_reason: 'TypeChecker could not resolve a callable signature'
  };
  const observed = node.parameters.map(parameter => checker.getTypeAtLocation(parameter));
  observed.push(checker.getReturnTypeOfSignature(signature));
  const labels = observed.map(type => checker.typeToString(type, node, ts.TypeFormatFlags.NoTruncation));
  const budget = {remaining: 256};
  const visited = new Set();
  const nestedUnknown = observed.some(type =>
    signatureTypeIsUnresolved(type, node, checker, visited, budget));
  const missingArrayContract = node.parameters.some(parameter =>
    requiresUnavailableArrayContract(parameter.type)) ||
    requiresUnavailableArrayContract(node.type);
  const unknown = nestedUnknown || missingArrayContract;
  return {
    parameter_types: labels.slice(0, -1), return_type: labels[labels.length - 1],
    api_signature: checker.signatureToString(signature, node, ts.TypeFormatFlags.NoTruncation),
    type_capability: unknown ? 'UNKNOWN' : 'SOURCE_BOUND_MAY',
    type_unknown_reason: missingArrayContract
      ? 'Snapshot has no standard array/tuple library contract'
      : (nestedUnknown ? 'TypeChecker signature contains unresolved nested types' : '')
  };
}

function functionMetrics(node, sf, checker, filesByAbsolutePath, propertyFacts, graphFacts, cachedSyntax) {
  let branches = 0;
  let maxNesting = 0;
  let nodeCount = 0;
  let nestedDefs = 0;
  const calls = [];
  const callsites = [];
  const callbackReferences = [];
  let hasJsx = false;
  const body = node.body || node;
  const branchKinds = new Set([
    ts.SyntaxKind.IfStatement, ts.SyntaxKind.ForStatement, ts.SyntaxKind.ForInStatement,
    ts.SyntaxKind.ForOfStatement, ts.SyntaxKind.WhileStatement, ts.SyntaxKind.DoStatement,
    ts.SyntaxKind.CaseClause, ts.SyntaxKind.ConditionalExpression, ts.SyntaxKind.CatchClause,
    ts.SyntaxKind.AmpersandAmpersandToken, ts.SyntaxKind.BarBarToken, ts.SyntaxKind.QuestionQuestionToken
  ]);
  const nestingKinds = new Set([
    ts.SyntaxKind.IfStatement, ts.SyntaxKind.ForStatement, ts.SyntaxKind.ForInStatement,
    ts.SyntaxKind.ForOfStatement, ts.SyntaxKind.WhileStatement, ts.SyntaxKind.DoStatement,
    ts.SyntaxKind.SwitchStatement, ts.SyntaxKind.TryStatement
  ]);
  function visit(n, depth, root = false) {
    if (!cachedSyntax) nodeCount += 1;
    if (!root && isFunctionLike(n)) { if (!cachedSyntax) nestedDefs += 1; return; }
    if (!cachedSyntax && (ts.isJsxElement(n) || ts.isJsxSelfClosingElement(n) || ts.isJsxFragment(n))) hasJsx = true;
    // A JSX attribute carrying a function value is a source-bound callable
    // reference. Rendering or invoking the function is NOT established here.
    if (graphFacts && ts.isJsxAttribute(n) && n.initializer && ts.isJsxExpression(n.initializer) &&
        n.initializer.expression) {
      const expression = unwrap(n.initializer.expression);
      const target = isFunctionLike(expression)
        ? implementationTarget(expression, nodeName(expression, sf, checker), filesByAbsolutePath)
        : referencedFunction(expression, checker, filesByAbsolutePath, propertyFacts);
      const contextual = checker.getContextualType(expression);
      const typed = Boolean(contextual &&
        checker.getSignaturesOfType(contextual, ts.SignatureKind.Call).length);
      const position = sf.getLineAndCharacterOfPosition(n.getStart(sf));
      callbackReferences.push({
        line: position.line + 1, column: position.character,
        attribute: n.name.getText(sf), target, typed
      });
    }
    if (!cachedSyntax && branchKinds.has(n.kind)) branches += 1;
    const nextDepth = depth + (nestingKinds.has(n.kind) ? 1 : 0);
    if (!cachedSyntax) maxNesting = Math.max(maxNesting, nextDepth);
    if (ts.isCallExpression(n)) {
      if (!cachedSyntax) calls.push(callName(n.expression, sf));
      const start = sf.getLineAndCharacterOfPosition(n.getStart(sf));
      const target = !n.questionDotToken
        ? referencedFunction(n.expression, checker, filesByAbsolutePath, propertyFacts) : null;
      callsites.push({
        line: start.line + 1, column: start.character,
        callee: callName(n.expression, sf),
        target
      });
    }
    ts.forEachChild(n, child => visit(child, nextDepth, false));
  }
  visit(body, 0, true);
  return {
    syntax: cachedSyntax || {
      branches, max_nesting: maxNesting, node_count: nodeCount, nested_defs: nestedDefs,
      calls, contains_jsx: hasJsx, wrapper_target: wrapperTarget(node, sf),
      shape: normalizedShape(body), has_body: Boolean(node.body)
    },
    semantic: {callsites, callback_references: callbackReferences}
  };
}

function bindingIdentifiers(name) {
  if (ts.isIdentifier(name)) return [name];
  if (ts.isObjectBindingPattern(name) || ts.isArrayBindingPattern(name)) {
    return name.elements.flatMap(element =>
      ts.isOmittedExpression(element) ? [] : bindingIdentifiers(element.name));
  }
  return [];
}

function authoredBinding(identifier, checker) {
  const symbol = checker.getSymbolAtLocation(identifier);
  if (!symbol) return {binding: null, reason: 'TypeChecker did not resolve this identifier'};
  const declarations = symbol.declarations || [];
  const declaration = symbol.valueDeclaration || declarations[0];
  if (!declaration) return {binding: null, reason: 'TypeChecker symbol has no declaration'};
  const declarationFile = declaration.getSourceFile();
  if (declarationFile.isDeclarationFile ||
      !declarationFile.fileName.startsWith('/__rqg_snapshot__/')) {
    return {binding: null, reason: ''};
  }
  const declarationName = declaration.name;
  const declaredIdentifiers = declarationName
    ? bindingIdentifiers(declarationName) : [];
  const bindingNode = declaredIdentifiers.find(candidate =>
    checker.getSymbolAtLocation(candidate) === symbol) || identifier;
  const position = declarationFile.getLineAndCharacterOfPosition(bindingNode.getStart(declarationFile));
  const sourcePath = path.posix.relative('/__rqg_snapshot__', declarationFile.fileName);
  if (!sourcePath || sourcePath.startsWith('../') || path.posix.isAbsolute(sourcePath)) {
    return {binding: null, reason: 'TypeChecker declaration is outside the source snapshot'};
  }
  return {
    binding: {
      path: sourcePath,
      line: position.line + 1,
      column: position.character + 1,
      name: identifier.text
    },
    reason: ''
  };
}

function isAssignmentOperator(kind) {
  return ASSIGNMENT_OPERATOR_KINDS.has(kind);
}

function isFlowRead(identifier) {
  const parent = identifier.parent;
  if (!parent) return false;
  if (ts.isTypeNode(parent) || ts.isQualifiedName(parent)) return false;
  if ((ts.isVariableDeclaration(parent) || ts.isParameter(parent) ||
       ts.isFunctionDeclaration(parent) || ts.isFunctionExpression(parent) ||
       ts.isClassDeclaration(parent) || ts.isClassExpression(parent) ||
       ts.isMethodDeclaration(parent) || ts.isPropertyDeclaration(parent) ||
       ts.isPropertySignature(parent) || ts.isMethodSignature(parent) ||
       ts.isTypeParameterDeclaration(parent) || ts.isBindingElement(parent)) &&
      parent.name === identifier) return false;
  if (ts.isPropertyAccessExpression(parent) && parent.name === identifier) return false;
  if ((ts.isPropertyAssignment(parent) || ts.isMethodDeclaration(parent) ||
       ts.isPropertyDeclaration(parent) || ts.isPropertySignature(parent) ||
       ts.isMethodSignature(parent)) && parent.name === identifier) return false;
  if ((ts.isImportSpecifier(parent) || ts.isExportSpecifier(parent) ||
       ts.isNamespaceImport(parent) || ts.isImportClause(parent)) &&
      parent.name === identifier) return false;
  if (ts.isJsxAttribute(parent) && parent.name === identifier) return false;
  if ((ts.isJsxOpeningElement(parent) || ts.isJsxClosingElement(parent) ||
       ts.isJsxSelfClosingElement(parent)) && parent.tagName === identifier &&
      /^[a-z]/.test(identifier.text)) return false;
  if (ts.isCatchClause(parent)) return false;
  if (ts.isLabeledStatement(parent) && parent.label === identifier) return false;
  if ((ts.isBreakStatement(parent) || ts.isContinueStatement(parent)) &&
      parent.label === identifier) return false;
  if (ts.isBinaryExpression(parent) && parent.left === identifier &&
      isAssignmentOperator(parent.operatorToken.kind)) return false;
  if ((ts.isPrefixUnaryExpression(parent) || ts.isPostfixUnaryExpression(parent)) &&
      (parent.operator === ts.SyntaxKind.PlusPlusToken ||
       parent.operator === ts.SyntaxKind.MinusMinusToken)) return false;
  return true;
}

function flowMetrics(node, sf, checker, filesByAbsolutePath, propertyFacts) {
  const points = [];
  const definitions = [];
  const uses = [];
  const calls = [];
  const edges = [];
  const gaps = [];
  const entry = sf.getLineAndCharacterOfPosition(node.getStart(sf));
  points.push({ordinal: 0, kind: 'FunctionEntry', line: entry.line + 1, column: entry.character + 1});

  function addPoint(statement) {
    const position = sf.getLineAndCharacterOfPosition(statement.getStart(sf));
    const ordinal = points.length;
    points.push({
      ordinal,
      kind: ts.SyntaxKind[statement.kind],
      line: position.line + 1,
      column: position.character + 1
    });
    return ordinal;
  }

  function addGap(kind, reason, sourceNode, pointOrdinal) {
    const position = sf.getLineAndCharacterOfPosition(sourceNode.getStart(sf));
    gaps.push({
      kind, reason, point_ordinal: pointOrdinal,
      line: position.line + 1, column: position.character + 1
    });
  }

  function addDefinition(identifier, pointOrdinal, kind, valueNode) {
    const resolved = authoredBinding(identifier, checker);
    const position = sf.getLineAndCharacterOfPosition(identifier.getStart(sf));
    if (!resolved.binding) {
      if (resolved.reason) {
        addGap('unresolved_definition_binding', resolved.reason, identifier, pointOrdinal);
      }
      return;
    }
    const valuePosition = valueNode
      ? sf.getLineAndCharacterOfPosition(valueNode.getStart(sf)) : null;
    definitions.push({
      name: identifier.text,
      binding: resolved.binding,
      point_ordinal: pointOrdinal,
      kind,
      line: position.line + 1,
      column: position.character + 1,
      value: valuePosition ? {
        line: valuePosition.line + 1,
        column: valuePosition.character + 1,
        kind: ts.SyntaxKind[valueNode.kind]
      } : null
    });
  }

  function addUse(identifier, pointOrdinal) {
    const resolved = authoredBinding(identifier, checker);
    if (!resolved.binding) {
      if (resolved.reason) {
        addGap('unresolved_variable_reference', resolved.reason, identifier, pointOrdinal);
      }
      return;
    }
    const position = sf.getLineAndCharacterOfPosition(identifier.getStart(sf));
    uses.push({
      name: identifier.text,
      binding: resolved.binding,
      point_ordinal: pointOrdinal,
      line: position.line + 1,
      column: position.character + 1
    });
  }

  function collectFacts(root, pointOrdinal) {
    function visit(current) {
      if (current !== root && (isFunctionLike(current) || ts.isStatement(current) ||
          ts.isCaseClause(current) || ts.isDefaultClause(current) ||
          ts.isCatchClause(current))) return;
      if (ts.isVariableDeclaration(current)) {
        for (const identifier of bindingIdentifiers(current.name)) {
          addDefinition(identifier, pointOrdinal, 'variable', current.initializer || null);
        }
      }
      if (ts.isBinaryExpression(current) && isAssignmentOperator(current.operatorToken.kind)) {
        if (ts.isIdentifier(current.left)) {
          if (current.operatorToken.kind !== ts.SyntaxKind.EqualsToken) {
            addUse(current.left, pointOrdinal);
          }
          addDefinition(current.left, pointOrdinal, 'assignment', current.right);
        } else if (ts.isArrayLiteralExpression(current.left) ||
                   ts.isObjectLiteralExpression(current.left)) {
          addGap(
            'destructuring_assignment_not_lowered',
            'Destructuring assignment does not yet have a variable-level write mapping',
            current.left,
            pointOrdinal
          );
          visit(current.right);
          return;
        } else {
          addGap(
            'memory_write_not_lowered',
            'Property and indexed writes are not yet represented as memory locations',
            current.left,
            pointOrdinal
          );
        }
      }
      if ((ts.isPrefixUnaryExpression(current) || ts.isPostfixUnaryExpression(current)) &&
          (current.operator === ts.SyntaxKind.PlusPlusToken ||
           current.operator === ts.SyntaxKind.MinusMinusToken) &&
          ts.isIdentifier(current.operand)) {
        addUse(current.operand, pointOrdinal);
        addDefinition(current.operand, pointOrdinal, 'update', current);
      }
      if (ts.isCallExpression(current)) {
        const position = sf.getLineAndCharacterOfPosition(current.getStart(sf));
        const target = !current.questionDotToken
          ? referencedFunction(current.expression, checker, filesByAbsolutePath, propertyFacts)
          : null;
        calls.push({
          point_ordinal: pointOrdinal,
          line: position.line + 1,
          column: position.character + 1,
          callee: callName(current.expression, sf),
          target,
          actuals: current.arguments.map((argument, index) => {
            const actualPosition = sf.getLineAndCharacterOfPosition(argument.getStart(sf));
            const binding = ts.isIdentifier(argument)
              ? authoredBinding(argument, checker).binding : null;
            return {
              index,
              line: actualPosition.line + 1,
              column: actualPosition.character + 1,
              text: argument.getText(sf),
              binding
            };
          })
        });
      }
      if (ts.isConditionalExpression(current) ||
          (ts.isBinaryExpression(current) && [
            ts.SyntaxKind.AmpersandAmpersandToken,
            ts.SyntaxKind.BarBarToken,
            ts.SyntaxKind.QuestionQuestionToken
          ].includes(current.operatorToken.kind))) {
        addGap(
          'short_circuit_expression_not_lowered',
          'Conditional and short-circuit expression edges are not lowered',
          current,
          pointOrdinal
        );
      }
      if (ts.isIdentifier(current) && isFlowRead(current)) addUse(current, pointOrdinal);
      ts.forEachChild(current, visit);
    }
    if (!isFunctionLike(root)) visit(root);
  }

  function isControl(statement) {
    return ts.isIfStatement(statement) || ts.isForStatement(statement) ||
      ts.isForInStatement(statement) || ts.isForOfStatement(statement) ||
      ts.isWhileStatement(statement) || ts.isDoStatement(statement) ||
      ts.isSwitchStatement(statement) || ts.isTryStatement(statement) ||
      ts.isWithStatement(statement);
  }

  function isTerminal(statement) {
    return ts.isReturnStatement(statement) || ts.isThrowStatement(statement) ||
      ts.isBreakStatement(statement) || ts.isContinueStatement(statement);
  }

  function collectSingleStatement(statement) {
    if (ts.isBlock(statement)) collectStatementList(statement.statements, false);
    else collectStatementList([statement], false);
  }

  function collectNestedStatements(statement, pointOrdinal) {
    if (ts.isBlock(statement)) {
      collectStatementList(statement.statements, false);
    } else if (ts.isIfStatement(statement)) {
      collectSingleStatement(statement.thenStatement);
      if (statement.elseStatement) collectSingleStatement(statement.elseStatement);
    } else if (ts.isForStatement(statement) || ts.isForInStatement(statement) ||
               ts.isForOfStatement(statement) || ts.isWhileStatement(statement) ||
               ts.isDoStatement(statement) || ts.isWithStatement(statement)) {
      collectSingleStatement(statement.statement);
    } else if (ts.isSwitchStatement(statement)) {
      for (const clause of statement.caseBlock.clauses) {
        if (ts.isCaseClause(clause)) collectFacts(clause.expression, pointOrdinal);
        collectStatementList(clause.statements, false);
      }
    } else if (ts.isTryStatement(statement)) {
      collectStatementList(statement.tryBlock.statements, false);
      if (statement.catchClause) {
        if (statement.catchClause.variableDeclaration) {
          addGap(
            'catch_binding_not_lowered',
            'Catch variable binding is not yet represented in Flow IR',
            statement.catchClause.variableDeclaration,
            pointOrdinal
          );
        }
        collectStatementList(statement.catchClause.block.statements, false);
      }
      if (statement.finallyBlock) collectStatementList(statement.finallyBlock.statements, false);
    } else if (ts.isLabeledStatement(statement)) {
      collectSingleStatement(statement.statement);
    }
  }

  function collectStatementList(statements, connectEntry) {
    const rows = [];
    for (const statement of statements) {
      const pointOrdinal = addPoint(statement);
      rows.push({statement, pointOrdinal});
      collectFacts(statement, pointOrdinal);
      if (isControl(statement)) {
        addGap(
          'control_flow_edges_not_lowered',
          `${ts.SyntaxKind[statement.kind]} branch/loop edges are not yet lowered`,
          statement,
          pointOrdinal
        );
      } else if (ts.isBreakStatement(statement) || ts.isContinueStatement(statement)) {
        addGap(
          'loop_transfer_not_lowered',
          `${ts.SyntaxKind[statement.kind]} target is not yet lowered`,
          statement,
          pointOrdinal
        );
      }
      collectNestedStatements(statement, pointOrdinal);
    }
    if (connectEntry && rows.length) {
      edges.push({source_ordinal: 0, target_ordinal: rows[0].pointOrdinal, kind: 'normal'});
    }
    for (let index = 1; index < rows.length; index += 1) {
      const previous = rows[index - 1];
      if (!isControl(previous.statement) && !isTerminal(previous.statement)) {
        edges.push({
          source_ordinal: previous.pointOrdinal,
          target_ordinal: rows[index].pointOrdinal,
          kind: 'normal'
        });
      }
    }
  }

  const hasBody = Boolean(node.body);
  if (node.body && ts.isBlock(node.body)) {
    for (const parameter of node.parameters || []) {
      for (const identifier of bindingIdentifiers(parameter.name)) {
        addDefinition(identifier, 0, 'parameter', null);
      }
    }
    collectStatementList(node.body.statements, true);
  } else if (node.body) {
    for (const parameter of node.parameters || []) {
      for (const identifier of bindingIdentifiers(parameter.name)) {
        addDefinition(identifier, 0, 'parameter', null);
      }
    }
    const expressionPosition = sf.getLineAndCharacterOfPosition(node.body.getStart(sf));
    const expressionOrdinal = addPoint(node.body);
    points[expressionOrdinal] = {
      ...points[expressionOrdinal], kind: 'ExpressionBody',
      line: expressionPosition.line + 1, column: expressionPosition.character + 1
    };
    collectFacts(node.body, expressionOrdinal);
    edges.push({source_ordinal: 0, target_ordinal: expressionOrdinal, kind: 'normal'});
  }

  return {has_body: hasBody, points, definitions, uses, calls, edges, gaps};
}

function unwrap(node) {
  let current = node;
  while (current && (ts.isParenthesizedExpression(current) ||
         (ts.isAsExpression && ts.isAsExpression(current)) ||
         (ts.isTypeAssertionExpression && ts.isTypeAssertionExpression(current)))) current = current.expression;
  return current;
}

function propertyName(node, sf) {
  if (!node) return '';
  if (ts.isIdentifier(node)) return node.text;
  if (ts.isStringLiteral(node) || ts.isNumericLiteral(node)) return String(node.text);
  return node.getText ? node.getText(sf) : '';
}

function walkReceiverScope(root, visit) {
  function walk(node) {
    if (node !== root && ((isFunctionLike(node) && !ts.isArrowFunction(node)) ||
        ts.isClassDeclaration(node) || ts.isClassExpression(node))) return;
    visit(node);
    ts.forEachChild(node, walk);
  }
  walk(root);
}

function ownerRefs(node, checker) {
  const calls = [];
  const refs = [];
  if (ts.isArrowFunction(node)) return {calls, refs};
  const aliases = new Set();
  walkReceiverScope(node, child => {
    if (ts.isVariableDeclaration(child) && isConstVariableDeclaration(child) &&
        ts.isIdentifier(child.name) && unwrap(child.initializer)?.kind === ts.SyntaxKind.ThisKeyword) {
      aliases.add(checker.getSymbolAtLocation(child.name));
    }
  });
  walkReceiverScope(node, child => {
    if (!ts.isPropertyAccessExpression(child)) return;
    const receiver = unwrap(child.expression);
    const symbol = ts.isIdentifier(receiver) ? checker.getSymbolAtLocation(receiver) : null;
    if (receiver.kind !== ts.SyntaxKind.ThisKeyword && !(symbol && aliases.has(symbol))) return;
    refs.push(child.name.text);
    if (ts.isCallExpression(child.parent) && child.parent.expression === child) {
      calls.push(child.name.text);
    }
  });
  return {calls, refs};
}

function ownershipIdentity(declaration) {
  const file = declaration.getSourceFile();
  return JSON.stringify([file.fileName, declaration.getStart(file)]);
}

function ownershipDeclaration(node, checker) {
  let symbol = checker.getSymbolAtLocation(unwrap(node));
  if (symbol && (symbol.flags & ts.SymbolFlags.Alias)) symbol = checker.getAliasedSymbol(symbol);
  return symbol?.valueDeclaration;
}

function scriptKind(language, filePath) {
  if (language === 'typescript') return filePath.endsWith('.tsx') ? ts.ScriptKind.TSX : ts.ScriptKind.TS;
  return filePath.endsWith('.jsx') ? ts.ScriptKind.JSX : ts.ScriptKind.JS;
}

function methodBag(decl, sf, checker) {
  const methods = [];
  for (const prop of decl.initializer.properties) {
    let bodyNode = null;
    if (ts.isMethodDeclaration(prop)) bodyNode = prop;
    else if (ts.isPropertyAssignment(prop) && (ts.isFunctionExpression(prop.initializer) || ts.isArrowFunction(prop.initializer))) bodyNode = prop.initializer;
    if (!bodyNode || !bodyNode.body) continue;
    const refs = ownerRefs(bodyNode, checker);
    methods.push({name: propertyName(prop.name, sf), line: sf.getLineAndCharacterOfPosition(prop.getStart(sf)).line + 1, calls: refs.calls, refs: refs.refs});
  }
  return methods;
}

function scriptClass(statement, sf, checker) {
  const info = {identity: ownershipIdentity(statement), methods: [], constructor_fields: []};
  for (const member of statement.members) {
    if (ts.isConstructorDeclaration(member)) {
      walkReceiverScope(member, node => {
        if (ts.isBinaryExpression(node) && node.operatorToken.kind === ts.SyntaxKind.EqualsToken &&
            ts.isPropertyAccessExpression(node.left) && node.left.expression.kind === ts.SyntaxKind.ThisKeyword) {
          info.constructor_fields.push(node.left.name.text);
        }
      });
    } else if (ts.isMethodDeclaration(member) && member.body) {
      const refs = ownerRefs(member, checker);
      info.methods.push({name: propertyName(member.name, sf), line: sf.getLineAndCharacterOfPosition(member.getStart(sf)).line + 1, calls: refs.calls, refs: refs.refs});
    }
  }
  info.constructor_fields = [...new Set(info.constructor_fields)];
  return info;
}

function scriptOwnership(sf, checker) {
  const imports = [];
  const bags = [];
  const classes = [];
  const compositions = [];
  const fixedBagMethods = new Map();
  const directCompositions = new Map();
  for (const statement of sf.statements) {
    if (ts.isImportDeclaration(statement) && statement.moduleSpecifier && ts.isStringLiteral(statement.moduleSpecifier)) {
      imports.push(statement.moduleSpecifier.text);
    }
    if (ts.isVariableStatement(statement)) {
      for (const decl of statement.declarationList.declarations) {
        if (!ts.isIdentifier(decl.name) || !decl.initializer || !ts.isObjectLiteralExpression(decl.initializer)) continue;
        const methods = methodBag(decl, sf, checker);
        if (methods.length) bags.push({identity: ownershipIdentity(decl), methods});
      }
    }
    if (ts.isClassDeclaration(statement) && statement.name) {
      classes.push(scriptClass(statement, sf, checker));
    }
  }
  function walkComposition(node) {
    if (ts.isCallExpression(node) && ts.isPropertyAccessExpression(node.expression) &&
        ts.isIdentifier(node.expression.expression) && node.expression.expression.text === 'Object' &&
        !checker.getSymbolAtLocation(node.expression.expression) &&
        node.expression.name.text === 'assign' && node.arguments.length >= 2) {
      // The snapshot program omits the standard library. Keep the existing
      // global Object.assign structural convention, excluding bound shadows.
      const first = unwrap(node.arguments[0]);
      if (ts.isPropertyAccessExpression(first) && first.name.text === 'prototype') {
        const owner = ownershipDeclaration(first.expression, checker);
        if (owner && ts.isClassDeclaration(owner) && owner.name) {
          const bagIds = node.arguments.slice(1).map(arg => {
            const entry = ownershipDeclaration(arg, checker);
            if (!entry || !ts.isVariableDeclaration(entry) || !entry.initializer ||
                !ts.isObjectLiteralExpression(entry.initializer)) return null;
            const identity = ownershipIdentity(entry);
            const properties = entry.initializer.properties;
            if (isConstVariableDeclaration(entry) && properties.length &&
                properties.every(prop => ts.isMethodDeclaration(prop) && prop.body &&
                  !ts.isComputedPropertyName(prop.name))) {
              const names = properties.map(prop => propertyName(prop.name, entry.getSourceFile()));
              if (!names.includes('__proto__')) fixedBagMethods.set(identity, names);
            }
            return identity;
          });
          const composition = {class_name: owner.name.text, class_identity: ownershipIdentity(owner), bags: bagIds};
          compositions.push(composition);
          const statement = node.parent;
          const inherits = owner.heritageClauses?.some(clause => clause.token === ts.SyntaxKind.ExtendsKeyword);
          if (ts.isExpressionStatement(statement) && statement.expression === node && statement.parent === sf &&
              !inherits && !owner.members.some(ts.isSetAccessorDeclaration)) {
            directCompositions.set(statement, composition);
          }
        }
      }
    }
    ts.forEachChild(node, walkComposition);
  }
  walkComposition(sf);

  const combined = new Set();
  let consecutive = [];
  function finishComposition() {
    if (consecutive.length < 2) return;
    const bagIds = consecutive.flatMap(composition => composition.bags);
    if (!bagIds.every(identity => fixedBagMethods.has(identity))) return;
    const names = bagIds.flatMap(identity => fixedBagMethods.get(identity));
    if (new Set(names).size !== names.length) return;
    const [first, ...rest] = consecutive;
    first.bags = bagIds;
    rest.forEach(composition => combined.add(composition));
  }
  // Consecutive direct writes to one prototype install all disjoint methods.
  // Assignments in control branches, or separated by another statement, keep
  // their original scopes.
  for (const statement of sf.statements) {
    const current = directCompositions.get(statement);
    if (!current || consecutive[0]?.class_identity !== current.class_identity) {
      finishComposition();
      consecutive = [];
    }
    if (current) consecutive.push(current);
  }
  finishComposition();

  return {imports, bags, classes, compositions: compositions.filter(composition => !combined.has(composition))};
}

function parseScript(item, programContext) {
  const syntaxCache = scriptContentCache(item);
  const cachedSyntax = readScriptContent(syntaxCache);
  const syntaxFacts = Object.create(null);
  const absolute = path.posix.normalize(path.posix.join('/__rqg_snapshot__', item.path));
  const sf = programContext.program.getSourceFile(absolute);
  if (!sf) throw new Error(`source omitted from TypeScript program: ${item.path}`);
  const definitions = [];
  // 默认图协议保留完整投影；质量入口明确声明自己的事实消费范围。
  const graphFacts = item.graph_facts !== false;
  const exportsByPosition = graphFacts ? compilerExportNames(
    sf, programContext.checker, programContext.byPath, programContext.propertyFacts) : null;
  const moduleDirectives = graphFacts ? sourceDirectives(sf.statements) : null;
  const stack = [];
  function walk(node) {
    let pushed = false;
    if ((ts.isClassDeclaration(node) || ts.isClassExpression(node)) && node.name) {
      stack.push(node.name.text);
      pushed = true;
    }
    if (isFunctionLike(node)) {
      const name = nodeName(node, sf, programContext.checker);
      const start = sf.getLineAndCharacterOfPosition(node.getStart(sf));
      const end = sf.getLineAndCharacterOfPosition(node.end);
      const qualname = [...stack, name].join('.');
      const positionKey = JSON.stringify([node.kind, node.getStart(sf), node.end]);
      const syntax = cachedSyntax?.[positionKey];
      if (!syntax) scriptWork.syntax_collections++;
      const metrics = functionMetrics(node, sf, programContext.checker,
        programContext.byPath, programContext.propertyFacts, graphFacts, syntax);
      syntaxFacts[positionKey] = metrics.syntax;
      const definition = {
        name, qualname, kind: callableKind(node), declaration_kind: ts.SyntaxKind[node.kind],
        binding: implementationBinding(node, sf, programContext.checker, name),
        scope_key: scopeKey(node, sf, programContext.checker), line: start.line + 1, column: start.character + 1,
        end_line: end.line + 1, parameter_count: (node.parameters || []).length,
        ...metrics.syntax, ...metrics.semantic
      };
      if (graphFacts) {
        const exportedNames = (exportsByPosition.get(node.getStart(sf)) || []).sort();
        Object.assign(definition, {
          ...(item.statistics_only === true ? {} : {
            parameter_names: (node.parameters || []).map(p => p.name.getText(sf))
          }),
          exported_names: exportedNames,
          module_directives: moduleDirectives,
          function_directives: node.body && ts.isBlock(node.body)
            ? sourceDirectives(node.body.statements) : [],
          next_route_candidate: routeHandlerCandidate(item.path, exportedNames),
          async_declared: Boolean(node.modifiers && node.modifiers.some(
            modifier => modifier.kind === ts.SyntaxKind.AsyncKeyword)),
          ...compilerSignature(node, programContext.checker),
          ...(item.statistics_only === true ? {} : {
            api_docstring: apiDocumentation(node, programContext.checker),
            flow: item.language === 'typescript'
              ? flowMetrics(node, sf, programContext.checker, programContext.byPath, programContext.propertyFacts)
              : {has_body: Boolean(node.body), points: [], definitions: [], uses: [], calls: [], edges: [], gaps: []}
          })
        });
      }
      definitions.push(definition);
      stack.push(name); pushed = true;
    }
    ts.forEachChild(node, walk);
    if (pushed) stack.pop();
  }
  walk(sf);
  if (syntaxCache && !cachedSyntax) {
    storeCssCache(syntaxCache.filename, syntaxCache.key, syntaxFacts);
  }

  const identifierRefs = Object.create(null);
  const symbolRefs = Object.create(null);
  function countIdentifiers(node) {
    if (ts.isIdentifier(node)) identifierRefs[node.text] = (identifierRefs[node.text] || 0) + 1;
    if (ts.isPropertyAssignment(node) && ts.isStringLiteral(node.initializer) &&
        /^[A-Za-z_$][A-Za-z0-9_$]*$/.test(node.initializer.text)) {
      const name = node.initializer.text;
      symbolRefs[name] = (symbolRefs[name] || 0) + 1;
    }
    ts.forEachChild(node, countIdentifiers);
  }
  countIdentifiers(sf);

  const {imports, bags, classes, compositions} = scriptOwnership(sf, programContext.checker);

  return {
    path: item.path, language: item.language, bytes: Buffer.byteLength(item.source),
    source_sha256: crypto.createHash('sha256').update(item.source, 'utf8').digest('hex'),
    toolchain_id: `node-${process.version}-sha256-${nodeExecutableSha256}`,
    provider_version: `${ts.version}+sha256-${typescriptEntrySha256}`,
    project_config_path: programContext.configPath,
    project_config_sha256: programContext.configSha256,
    check_js: programContext.checkJs,
    invocation_digest: '',
    lines: item.source.split(/\r?\n/).length,
    diagnostics: sf.parseDiagnostics.map(d => ({
      start: d.start || 0, length: d.length || 0,
      message: ts.flattenDiagnosticMessageText(d.messageText, ' ')
    })),
    definitions, identifier_refs: identifierRefs, symbol_refs: symbolRefs, imports, bags, classes, compositions,
    type_escapes: (item.source.match(/@type\s*\{\s*any\s*\}/g) || []).length +
      (item.source.match(/@typedef\s*\{\s*any\s*\}/g) || []).length
  };
}

function parseCss(item) {
  const errors = [];
  const rules = [];
  let root;
  try { root = postcss.parse(item.source, {from: item.path}); }
  catch (error) {
    errors.push(String(error));
    return {path: item.path, language: item.language, bytes: Buffer.byteLength(item.source), lines: item.source.split(/\r?\n/).length, errors, rules};
  }
  root.walkRules(rule => {
    const declarations = [];
    rule.walkDecls(decl => declarations.push({
      prop: decl.prop, value: decl.value, important: decl.important,
      line: decl.source && decl.source.start ? decl.source.start.line : 0
    }));
    const normalized = declarations.map(d => `${d.prop}:${d.value}${d.important ? '!important' : ''}`).sort().join(';');
    rules.push({
      selector: rule.selector,
      line: rule.source && rule.source.start ? rule.source.start.line : 0,
      end_line: rule.source && rule.source.end ? rule.source.end.line : 0,
      declarations: declarations.length,
      normalized
    });
  });
  return {path: item.path, language: item.language, bytes: Buffer.byteLength(item.source), lines: item.source.split(/\r?\n/).length, errors, rules};
}

// CSS facts are independent of TS Programs. Bind successful parse results to the
// exact parser, Node runtime and loaded PostCSS dependency closure. Source-map
// annotations may read external files; those inputs retain the original parse path.
function cssProviderIdentity() {
  const modules = new Map();
  const pending = [require.cache[require.resolve(postcssEntry)]];
  while (pending.length) {
    const module = pending.pop();
    if (modules.has(module.filename)) continue;
    modules.set(module.filename, crypto.createHash('sha256')
      .update(fs.readFileSync(module.filename)).digest('hex'));
    pending.push(...module.children);
  }
  return crypto.createHash('sha256').update(JSON.stringify([
    parserSha256, nodeExecutableSha256, dependencyLock.node, postcssPackage,
    [...modules].sort(([a], [b]) => a.localeCompare(b))
  ])).digest('hex');
}

function readCssCache(filename, key) {
  let raw;
  try { raw = fs.readFileSync(filename, 'utf8'); }
  catch (error) {
    if (error.code === 'ENOENT') return null;
    throw error;
  }
  const newline = raw.indexOf('\n');
  if (newline < 0) return null;
  const body = raw.slice(newline + 1);
  if (raw.slice(0, newline) !== crypto.createHash('sha256').update(body).digest('hex')) return null;
  const payload = JSON.parse(body);
  return payload.key === key ? payload.facts : null;
}

function storeCssCache(filename, key, facts) {
  const body = JSON.stringify({key, facts});
  const digest = crypto.createHash('sha256').update(body).digest('hex');
  const temporary = fs.mkdtempSync(path.join(path.dirname(filename), '.write-'));
  try {
    const file = path.join(temporary, 'facts.json');
    fs.writeFileSync(file, `${digest}\n${body}`, {mode: 0o600});
    fs.renameSync(file, filename);
  } finally { fs.rmSync(temporary, {recursive: true, force: true}); }
}

function cachedCss(item, directory, identity) {
  // PostCSS PreviousMap loads external files for sourceMappingURL annotations.
  // Avoid sharing those facts until their external readset can be authenticated.
  if (!directory || item.source.includes('sourceMappingURL')) return parseCss(item);
  const key = crypto.createHash('sha256').update(identity).update('\0').update(item.source).digest('hex');
  const filename = path.join(directory, `${key}.json`);
  const cached = readCssCache(filename, key);
  if (cached !== null) return {path: item.path, ...cached};
  const result = parseCss(item);
  // Failed parses may contain path-specific diagnostic messages.
  if (result.errors.length === 0) {
    const {path: _sourcePath, ...facts} = result;
    storeCssCache(filename, key, facts);
  }
  return result;
}

// Syntax facts contain no checker objects and are scoped to exact source,
// path, language and provider identity. The checker still does its own work.
function scriptContentCache(item) {
  const directory = process.env.NODE_OPTIONS ? null : process.env.RQG_SCRIPT_CONTENT_CACHE;
  if (!directory) return null;
  const key = crypto.createHash('sha256').update(JSON.stringify([
    'script-content-v1', parserSha256, ts.version, typescriptEntrySha256,
    process.version, nodeExecutableSha256, item.path, item.language, item.source
  ])).digest('hex');
  return {key, filename: path.join(directory, `${key}.json`)};
}

function readScriptContent(cache) {
  if (!cache) return null;
  try {
    const value = readCssCache(cache.filename, cache.key);
    return value && typeof value === 'object' && !Array.isArray(value) ? value : null;
  } catch (error) {
    if (error instanceof SyntaxError) return null;
    throw error;
  }
}

// Until host readsets are verified, any script or config change invalidates
// the complete semantic snapshot. No TypeScript objects cross processes.
function scriptSnapshotCache(items, directory) {
  const inputs = items.filter(item => ['javascript', 'typescript', 'typescript-config'].includes(item.language));
  if (!directory || !inputs.some(item => item.language !== 'typescript-config')) return null;
  const key = crypto.createHash('sha256').update(JSON.stringify([
    'script-project-v1', parserSha256, ts.version, typescriptEntrySha256,
    postcssEntrySha256, process.version, nodeExecutableSha256, inputs
  ])).digest('hex');
  return {key, filename: path.join(directory, `${key}.json`)};
}

function readScriptSnapshot(cache) {
  if (!cache) return null;
  try {
    const payload = readCssCache(cache.filename, cache.key);
    return payload && Array.isArray(payload.facts) && Array.isArray(payload.readsets) ? payload : null;
  } catch (error) {
    if (error instanceof SyntaxError) return null;
    throw error;
  }
}

function processSnapshot(input, batchState) {
Object.assign(scriptWork, {programs: 0, source_parses: 0, source_reuses: 0, syntax_collections: 0, property_collections: 0, project_hits: 0, project_misses: 0});
const output = [];
const items = input.filter(item => item && typeof item.path === 'string' && typeof item.source === 'string');
// Preloaded Node hooks can change parser semantics outside the locked module closure.
const scriptCache = scriptSnapshotCache(items, process.env.NODE_OPTIONS ? null : process.env.RQG_SCRIPT_PROJECT_CACHE);
let cachedScripts = readScriptSnapshot(scriptCache);
const scriptCacheHit = cachedScripts !== null;
let scriptFacts = cachedScripts?.facts;
let scriptReadsets = cachedScripts?.readsets;
let projectReceipts = (scriptReadsets || []).map(readset => ({
  config: readset.configPath, roots: readset.roots, status: 'REUSED', reason: 'SNAPSHOT_IDENTITY_MATCH'
}));
if (!scriptCacheHit) {
  const programContexts = createSnapshotPrograms(items, batchState);
  scriptFacts = [];
  scriptReadsets = programContexts.readsets;
  projectReceipts = programContexts.groups.map(group => ({
    config: group.readset.configPath, roots: group.readset.roots,
    status: group.saved ? 'REUSED' : 'REBUILT', reason: group.reason
  }));
  for (const item of items) {
    if (item.language === 'javascript' || item.language === 'typescript') {
      const absolute = path.posix.normalize(path.posix.join('/__rqg_snapshot__', item.path));
      const context = programContexts.get(absolute);
      const fact = context.cachedFacts ? context.cachedFacts[absolute] : parseScript(item, context);
      scriptFacts.push(fact);
    }
  }
  const factsByPath = new Map(scriptFacts.map(fact => [
    path.posix.normalize(path.posix.join('/__rqg_snapshot__', fact.path)), fact]));
  for (const group of programContexts.groups) {
    if (group.saved) continue;
    const {context, readset, projectCache} = group;
    const scope = readset.reads.find(read => read.operation === 'propertyScope').result;
    const content = scope.map(filename => {
      const source = context.byPath.get(path.posix.normalize(filename));
      return [filename, source ? crypto.createHash('sha256').update(source.source, 'utf8').digest('hex') : null];
    }).sort(([a], [b]) => a.localeCompare(b));
    const configs = readset.reads.filter(read => read.operation === 'readFile' &&
      read.result !== null && /(?:^|\/)[^/]+\.json$/i.test(read.arguments[0]))
      .map(read => [read.arguments[0], read.result])
      .sort(([a], [b]) => a.localeCompare(b));
    context.configSha256 = crypto.createHash('sha256').update(JSON.stringify(configs)).digest('hex');
    context.programDigest = crypto.createHash('sha256').update(JSON.stringify([
      readset.roots, content, context.configPath, context.configSha256
    ])).digest('hex');
    const facts = Object.create(null);
    for (const filename of readset.roots) {
      const fact = factsByPath.get(filename);
      const item = context.byPath.get(filename);
      fact.project_config_sha256 = context.configSha256;
      fact.invocation_digest = crypto.createHash('sha256').update(JSON.stringify([
        parserSha256, ts.version, typescriptEntrySha256, postcssEntrySha256,
        process.version, nodeExecutableSha256, context.programDigest,
        context.configPath, context.configSha256, context.checkJs,
        item.language, item.path, scriptProjection(item), fact.source_sha256,
        [...new Set(fact.definitions.flatMap(definition => definition.callsites
          .map(callsite => callsite.target?.path).filter(Boolean)))].sort().map(targetPath => {
            const target = context.byPath.get(path.posix.normalize(
              path.posix.join('/__rqg_snapshot__', targetPath)));
            return [targetPath, crypto.createHash('sha256').update(target.source, 'utf8').digest('hex')];
          })
      ])).digest('hex');
      facts[filename] = fact;
    }
    if (projectCache) storeCssCache(projectCache.filename, projectCache.key, {
      reads: readset.reads, fingerprint: programContexts.fingerprint(readset.reads, readset.roots), facts
    });
  }
  if (scriptCache) storeCssCache(scriptCache.filename, scriptCache.key, {facts: scriptFacts, readsets: scriptReadsets});
}
if (process.env.RQG_SCRIPT_CACHE_TRACE === '1') {
  process.stderr.write(JSON.stringify({script_project_cache: scriptCacheHit ? 'hit' : 'miss', ...scriptWork,
    ...(process.env.RQG_SCRIPT_READSET_TRACE === '1' ? {readsets: scriptReadsets} : {}),
    ...(process.env.RQG_SCRIPT_WORK_RECEIPTS === '1' ? {projects: projectReceipts} : {})}) + '\n');
}
const cssCacheDirectory = process.env.NODE_OPTIONS ? null : process.env.RQG_CSS_CONTENT_CACHE;
const cssIdentity = cssCacheDirectory && items.some(item => item.language === 'css') ? cssProviderIdentity() : null;
let scriptIndex = 0;
for (const item of items) {
  if (item.language === 'javascript' || item.language === 'typescript') output.push(scriptFacts[scriptIndex++]);
  else if (item.language === 'css') output.push(cachedCss(item, cssCacheDirectory, cssIdentity));
}
return output;
}

const input = readInput();
const batchState = {sources: new Map(), programs: new Map()};
const results = input.snapshots.map(snapshot => processSnapshot(snapshot, batchState));
process.stdout.write(JSON.stringify(input.single ? results[0] : results));
