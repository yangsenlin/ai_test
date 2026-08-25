"""Selenium browser adapter and token-efficient DOM extraction."""

from __future__ import annotations

import json
import re
import time
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urljoin, urlparse

from selenium import webdriver
from selenium.common.exceptions import (
    ElementClickInterceptedException,
    ElementNotInteractableException,
    TimeoutException,
    WebDriverException,
)
from selenium.webdriver import ActionChains, Keys
from selenium.webdriver.chrome.service import Service as ChromeService
from selenium.webdriver.common.by import By
from selenium.webdriver.edge.service import Service as EdgeService
from selenium.webdriver.firefox.service import Service as FirefoxService
from selenium.webdriver.remote.webdriver import WebDriver
from selenium.webdriver.remote.webelement import WebElement
from selenium.webdriver.support.ui import Select, WebDriverWait

from test_agent.config import AgentSettings
from test_agent.schemas import ContextStep, ElementTarget, PageSnapshot
from test_agent.ui.adapters import (
    SELECT_CONFIRM_SELECTORS,
    SELECT_OPTION_SELECTORS,
    SELECT_POPUP_SELECTORS,
    SELECT_SEARCH_SELECTORS,
    SELECT_TRIGGER_SELECTORS,
    VIRTUAL_SCROLL_SELECTORS,
    SelectFamily,
    detect_select_family,
    joined,
)
from test_agent.ui.context import SearchContext, enter_target_context, reset_context
from test_agent.ui.locator import deduplicate, find_elements
from test_agent.ui.overlay import active_layer as find_active_layer

_HAS_TEXT_SELECTOR_PATTERN = re.compile(
    r"^(?P<tag>[A-Za-z][\w-]*)?"
    r"(?P<classes>(?:\.[A-Za-z_][\w-]*)*)"
    r":has-text\((?P<quote>['\"])(?P<text>.*)(?P=quote)\)$"
)

_CLICK_FORM_CONTROL_SCRIPT = r"""
const root = arguments[0];
let control = null;
if (root.matches('input[type="radio"], input[type="checkbox"]')) {
  control = root;
} else {
  control = root.querySelector('input[type="radio"], input[type="checkbox"]');
}
if (!control && root.tagName === 'LABEL' && root.htmlFor) {
  const associated = document.getElementById(root.htmlFor);
  if (associated && associated.matches('input[type="radio"], input[type="checkbox"]')) {
    control = associated;
  }
}
if (!control) {
  return {clicked: false, reason: 'no-associated-form-control'};
}
if (control.disabled) {
  return {clicked: false, reason: 'disabled'};
}

const controlType = String(control.type || '').toLowerCase();
const before = Boolean(control.checked);
control.click();
if (controlType === 'radio' && !control.checked) {
  control.checked = true;
  control.dispatchEvent(new Event('input', {bubbles: true}));
  control.dispatchEvent(new Event('change', {bubbles: true}));
} else if (controlType === 'checkbox' && control.checked === before) {
  control.checked = !before;
  control.dispatchEvent(new Event('input', {bubbles: true}));
  control.dispatchEvent(new Event('change', {bubbles: true}));
}
return {
  clicked: true,
  control_type: controlType,
  checked_before: before,
  checked_after: Boolean(control.checked),
};
"""

_CUSTOM_SELECT_ROOT_SCRIPT = r"""
const element = arguments[0];
const rootSelector = [
  'nz-select', 'tinet-select', '.ant-select', '[role="combobox"]',
  '.el-select', '.weiteng-select', 'weiteng-select',
  'app-single-filter-select', 'app-multi-filter-select', '.van-field'
].join(',');
const direct = element.closest(rootSelector);
const group = element.closest(
  'nz-input-group, .ant-input-group-wrapper, .ant-input-group, '
  + 'nz-form-item, tc-form-item, .form-item'
);
return direct ||
  (group && group.querySelector(rootSelector)) ||
  element;
"""

_CUSTOM_SELECT_VALUE_SCRIPT = r"""
const element = arguments[0];
if ('value' in element && String(element.value || '').trim()) {
  return String(element.value).trim();
}
const rootSelector = [
  'nz-select', 'tinet-select', '.ant-select', '[role="combobox"]',
  '.el-select', '.weiteng-select', 'weiteng-select',
  'app-single-filter-select', 'app-multi-filter-select', '.van-field'
].join(',');
const direct = element.closest(rootSelector);
const group = element.closest(
  'nz-input-group, .ant-input-group-wrapper, .ant-input-group, '
  + 'nz-form-item, tc-form-item, .form-item'
);
const root = direct ||
  (group && group.querySelector(rootSelector)) ||
  element;
const bindGroup = root.closest(
  'nz-input-group, .ant-input-group-wrapper, .ant-input-group'
);
const bindInput = bindGroup && bindGroup.querySelector(
  'input:not(.ant-select-selection-search-input):not([role="combobox"])'
);
if (bindInput && String(bindInput.value || '').trim()) {
  return String(bindInput.value).trim();
}
const selectedNodes = root.querySelectorAll(
  '.ant-select-selection-item, .ant-select-selection-selected-value, '
  + '.el-select__selected-item, .el-tag, .van-field__control, '
  + '.selected-multiple-item, .selected-value'
);
if (selectedNodes.length) {
  const value = [...selectedNodes].map(selected => String(
    selected.getAttribute('title') || selected.textContent || ''
  ).trim()).filter(Boolean).join(', ');
  if (value) return value;
}
const input = root.querySelector('input');
return input ? String(input.value || '').trim() : '';
"""

_CUSTOM_SELECT_ASSOCIATED_OPTIONS_SCRIPT = r"""
const element = arguments[0];
const rootSelector = [
  'nz-select', 'tinet-select', '.ant-select', '[role="combobox"]',
  '.el-select', '.weiteng-select', 'weiteng-select',
  'app-single-filter-select', 'app-multi-filter-select', '.van-field'
].join(',');
const direct = element.closest(rootSelector);
const group = element.closest(
  'nz-input-group, .ant-input-group-wrapper, .ant-input-group, '
  + 'nz-form-item, tc-form-item, .form-item'
);
const root = direct ||
  (group && group.querySelector(rootSelector)) ||
  element;
const control = root.querySelector('[aria-controls], [aria-owns]') || element;
const ids = [
  control.getAttribute && control.getAttribute('aria-controls'),
  control.getAttribute && control.getAttribute('aria-owns')
].filter(Boolean).flatMap(value => String(value).split(/\s+/));
const result = [];
const seen = new Set();
for (const id of ids) {
  const container = document.getElementById(id);
  if (!container) continue;
  for (const option of container.querySelectorAll(
      '[role="option"], nz-option-item, tinet-option-item, '
      + '.ant-select-item-option, .el-select-dropdown__item, '
      + '.van-picker-column__item, .ui-select-choices-row, '
      + '.weiteng-select-dropdown li, [data-value]'
  )) {
    if (!seen.has(option)) {
      seen.add(option);
      result.push(option);
    }
  }
}
return result;
"""

_CUSTOM_SELECT_DIAGNOSTIC_SCRIPT = r"""
const element = arguments[0];
const rootSelector = [
  'nz-select', 'tinet-select', '.ant-select', '[role="combobox"]',
  '.el-select', '.weiteng-select', 'weiteng-select',
  'app-single-filter-select', 'app-multi-filter-select', '.van-field'
].join(',');
const direct = element.closest(rootSelector);
const group = element.closest(
  'nz-input-group, .ant-input-group-wrapper, .ant-input-group, '
  + 'nz-form-item, tc-form-item, .form-item'
);
const root = direct ||
  (group && group.querySelector(rootSelector)) ||
  element;
const control = root.querySelector('[aria-controls], [aria-owns]') || element;
return {
  root_tag: String(root.tagName || '').toLowerCase(),
  root_class: String(root.getAttribute && root.getAttribute('class') || '').slice(0, 300),
  aria_controls: String(
    control.getAttribute && control.getAttribute('aria-controls') || ''
  ).slice(0, 200),
  aria_owns: String(
    control.getAttribute && control.getAttribute('aria-owns') || ''
  ).slice(0, 200),
  aria_expanded: String(
    control.getAttribute && control.getAttribute('aria-expanded') || ''
  ),
  option_nodes: document.querySelectorAll(
              '[role="option"], nz-option-item, tinet-option-item, '
              + '.ant-select-item-option, .el-select-dropdown__item, '
              + '.van-picker-column__item, .ui-select-choices-row'
  ).length
};
"""

_CUSTOM_SELECT_POPUP_SCRIPT = r"""
const root = arguments[0];
const popupSelector = arguments[1];
const control = root.querySelector('[aria-controls], [aria-owns]') || root;
const ids = [
  control.getAttribute && control.getAttribute('aria-controls'),
  control.getAttribute && control.getAttribute('aria-owns')
].filter(Boolean).flatMap(value => String(value).split(/\s+/));
for (const id of ids) {
  const popup = document.getElementById(id);
  if (popup) return popup;
}
const rootRect = root.getBoundingClientRect();
const candidates = [...document.querySelectorAll(popupSelector)].filter(element => {
  const rect = element.getBoundingClientRect();
  const style = window.getComputedStyle(element);
  return rect.width > 0 && rect.height > 0
    && style.display !== 'none' && style.visibility !== 'hidden';
});
let best = null;
let bestScore = Number.NEGATIVE_INFINITY;
for (const popup of candidates) {
  const rect = popup.getBoundingClientRect();
  const style = window.getComputedStyle(popup);
  const zIndex = Number.parseInt(style.zIndex || '0', 10) || 0;
  const distance = Math.abs(rect.left - rootRect.left) + Math.abs(rect.top - rootRect.bottom);
  const score = zIndex * 100000 - distance;
  if (score > bestScore) {
    best = popup;
    bestScore = score;
  }
}
return best;
"""

_DATE_CELL_SCRIPT = r"""
const expected = arguments[0];
const candidates = [...document.querySelectorAll([
  '.ant-picker-cell:not(.ant-picker-cell-disabled)',
  '.el-date-table td:not(.disabled)',
  '.flatpickr-day:not(.flatpickr-disabled)',
  '[data-date]', '[role="gridcell"]'
].join(','))].filter(element => {
  const rect = element.getBoundingClientRect();
  const style = window.getComputedStyle(element);
  return rect.width > 0 && rect.height > 0
    && style.display !== 'none' && style.visibility !== 'hidden';
});
function isoDate(date) {
  if (!(date instanceof Date) || Number.isNaN(date.valueOf())) return '';
  const year = String(date.getFullYear()).padStart(4, '0');
  const month = String(date.getMonth() + 1).padStart(2, '0');
  const day = String(date.getDate()).padStart(2, '0');
  return year + '-' + month + '-' + day;
}
for (const element of candidates) {
  const direct = [
    element.getAttribute('title'),
    element.getAttribute('data-date'),
    element.dataset && element.dataset.date
  ].filter(Boolean);
  if (direct.some(value => String(value).slice(0, 10) === expected)) return element;
  if (element.dateObj && isoDate(element.dateObj) === expected) return element;
  const aria = element.getAttribute('aria-label');
  if (aria && isoDate(new Date(aria)) === expected) return element;
}
return null;
"""

_GRID_CELL_SCRIPT = r"""
const table = arguments[0];
const rowText = String(arguments[1] || '').replace(/\s+/g, ' ').trim();
const rowKey = String(arguments[2] || '');
const rowKeyAttribute = String(arguments[3] || 'data-row-key');
const column = String(arguments[4] || '').replace(/\s+/g, ' ').trim();
function visible(element) {
  const rect = element.getBoundingClientRect();
  const style = window.getComputedStyle(element);
  return rect.width > 0 && rect.height > 0
    && style.display !== 'none' && style.visibility !== 'hidden';
}
function identity(element) {
  return [
    element.getAttribute('data-column-key'),
    element.getAttribute('data-field'),
    element.getAttribute('data-col-id'),
    element.getAttribute('aria-label'),
    element.getAttribute('title'),
    element.textContent
  ].filter(Boolean).map(value => String(value).replace(/\s+/g, ' ').trim());
}
const headers = [...table.querySelectorAll(
  'thead th,[role="columnheader"],.ag-header-cell'
)].filter(visible);
const matchedHeaders = headers.filter(header => identity(header).includes(column));
if (!matchedHeaders.length) {
  return {error: 'column-not-found', column, available: headers.map(identity)};
}
const header = matchedHeaders[0];
const headerIndex = headers.indexOf(header);
const ariaColumnIndex = Number.parseInt(header.getAttribute('aria-colindex') || '', 10);
const columnKeys = new Set(identity(header));
const rows = [...table.querySelectorAll(
  'tbody tr,[role="row"],.ag-row'
)].filter(row => visible(row) && !row.querySelector('[role="columnheader"]'));
const matchedRows = rows.filter(row => {
  if (rowKey) return String(row.getAttribute(rowKeyAttribute) || '') === rowKey;
  const text = String(row.innerText || row.textContent || '').replace(/\s+/g, ' ').trim();
  return text.includes(rowText);
});
if (!matchedRows.length) {
  return {error: 'row-not-found', row_text: rowText, row_key: rowKey};
}
const distinctY = new Set(matchedRows.map(row => Math.round(row.getBoundingClientRect().y / 3)));
if (!rowKey && distinctY.size > 1) {
  return {error: 'ambiguous-row', count: matchedRows.length, positions: [...distinctY]};
}
const candidates = [];
for (const row of matchedRows) {
  const cells = [...row.querySelectorAll('td,[role="gridcell"],.ag-cell')].filter(visible);
  let cell = cells.find(candidate => identity(candidate).some(value => columnKeys.has(value)));
  if (!cell && Number.isFinite(ariaColumnIndex)) {
    cell = cells.find(
      candidate => Number.parseInt(candidate.getAttribute('aria-colindex') || '', 10)
        === ariaColumnIndex
    );
  }
  if (!cell) cell = cells[headerIndex] || null;
  if (cell) candidates.push(cell);
}
if (!candidates.length) {
  return {error: 'cell-not-found', column, header_index: headerIndex};
}
function score(cell) {
  const rect = cell.getBoundingClientRect();
  const x = Math.min(window.innerWidth - 1, Math.max(0, rect.left + rect.width / 2));
  const y = Math.min(window.innerHeight - 1, Math.max(0, rect.top + rect.height / 2));
  const hit = document.elementFromPoint(x, y);
  const hitScore = hit && (cell === hit || cell.contains(hit)) ? 1000000 : 0;
  return hitScore + rect.width * rect.height;
}
candidates.sort((left, right) => score(right) - score(left));
return {
  cell: candidates[0],
  row_matches: matchedRows.length,
  column_matches: matchedHeaders.length,
  column_index: Number.isFinite(ariaColumnIndex) ? ariaColumnIndex : headerIndex + 1
};
"""

_CUSTOM_OPTION_SELECTOR = (
    ".ant-select-dropdown:not(.ant-select-dropdown-hidden) "
    ".ant-select-item-option:not(.ant-select-item-option-disabled),"
    "[role='listbox'] [role='option']:not([aria-disabled='true']),"
    "[role='option']:not([aria-disabled='true']),"
    "nz-option-item:not(.ant-select-item-option-disabled),"
    ".ant-select-dropdown:not(.ant-select-dropdown-hidden) "
    ".cdk-virtual-scroll-content-wrapper > *,"
    "nz-option-container .ant-select-item-option:not(.ant-select-item-option-disabled)"
)

_OUTBOUND_CALL_BUTTON_SCRIPT = r"""
const anchor = arguments[0];
const input = anchor.matches('input, textarea')
  ? anchor
  : anchor.querySelector('input, textarea');
const anchorRect = (input || anchor).getBoundingClientRect();
const candidates = new Set();
const explicitSelector = [
  'button', '[role="button"]', '[onclick]', '[tabindex]:not([tabindex="-1"])',
  '.ant-input-group-addon', '.ant-input-suffix', '.anticon-phone',
  '[nztype="phone"]', '[data-icon="phone"]',
  '[nztooltiptitle="外呼"]', '[title="外呼"]', '[aria-label="外呼"]',
  '[class*="call"]', '[class*="phone"]', '[class*="tel"]'
].join(',');

for (const element of anchor.querySelectorAll(explicitSelector)) {
  candidates.add(element);
}
let root = anchor.parentElement;
for (let depth = 0; root && depth < 4; depth += 1, root = root.parentElement) {
  for (const element of root.querySelectorAll(explicitSelector)) {
    candidates.add(element);
  }
  for (const element of root.querySelectorAll('*')) {
    if (window.getComputedStyle(element).cursor === 'pointer') {
      candidates.add(element);
    }
  }
}

let best = null;
let bestScore = Number.POSITIVE_INFINITY;
for (const candidate of candidates) {
  if (candidate === anchor || candidate === input) continue;
  if (input && candidate.contains(input)) continue;
  if (candidate.disabled || candidate.getAttribute('aria-disabled') === 'true') continue;
  const rect = candidate.getBoundingClientRect();
  const style = window.getComputedStyle(candidate);
  if (
    rect.width <= 0 || rect.height <= 0 ||
    style.display === 'none' || style.visibility === 'hidden' ||
    rect.right < anchorRect.left - 16 ||
    rect.left > anchorRect.right + 200 ||
    rect.bottom < anchorRect.top - 20 || rect.top > anchorRect.bottom + 20
  ) {
    continue;
  }

  const identity = [
    candidate.tagName,
    candidate.getAttribute('class'),
    candidate.getAttribute('aria-label'),
    candidate.getAttribute('title'),
    candidate.getAttribute('nztooltiptitle'),
    candidate.getAttribute('nztype'),
    candidate.getAttribute('data-icon'),
    candidate.textContent
  ].filter(Boolean).join(' ').toLowerCase();
  let score = Math.abs(rect.left - anchorRect.right);
  if (/call|phone|tel|handset|outbound|呼叫|拨打/.test(identity)) score -= 1000;
  if (candidate.matches('[nztype="phone"], [data-icon="phone"], .anticon-phone')) {
    score -= 800;
  }
  if (candidate.tagName === 'BUTTON' || candidate.getAttribute('role') === 'button') {
    score -= 200;
  }
  if (style.cursor === 'pointer') score -= 100;
  if (/grid|drag|handle|menu|alarm|rescue/.test(identity)) score += 1000;
  if (score < bestScore) {
    best = candidate;
    bestScore = score;
  }
}
return best;
"""

_DOM_SNAPSHOT_SCRIPT = r"""
const maxElements = arguments[0];
const sensitiveValues = new Set((arguments[1] || []).filter(Boolean));
const baseContext = arguments[2] || [];
const offsetX = Number(arguments[3] || 0);
const offsetY = Number(arguments[4] || 0);
const markOffset = Number(arguments[5] || 0);
const selector = [
  'a', 'button', 'input', 'textarea', 'select', 'summary', 'label', 'canvas',
  '[role="button"]', '[role="link"]', '[role="checkbox"]', '[role="radio"]',
  '[role="switch"]', '[role="tab"]', '[role="menuitem"]', '[role="treeitem"]',
  '[role="gridcell"]', '[role="columnheader"]', '[role="combobox"]',
  '[role="option"]', '[role="dialog"]', '[role="menu"]', '[role="listbox"]',
  '[nz-button]', '[nz-tooltip]', 'nz-select', 'tinet-select',
  '.ant-select-selector', '.ant-select-arrow', '.ant-select-item-option',
  'nz-option-item', '.ant-input-group-addon', '.ant-input-suffix',
  'nz-tree-node-title', 'nz-tree-node-checkbox', 'nz-tree-node-switcher',
  '.ant-tree-node-content-wrapper', '.ant-tree-checkbox',
  '.ant-cascader-menu-item', '.ant-picker-cell', '.ant-pagination-item',
  '.el-select', '.el-select-dropdown__item', '.el-cascader-node',
  '.van-cell', '.van-picker-column__item', '.weiteng-select',
  '.ui-select-choices-row', 'tbody tr', 'th', 'td',
  'svg [data-element-id]', 'svg [model-id]',
  '.anticon-phone', '[nztype="phone"]', '[data-icon="phone"]',
  '[class*="call"]', '[class*="phone"]', '[class*="tel"]',
  '[contenteditable="true"]',
  '[onclick]', '[tabindex]:not([tabindex="-1"])'
].join(',');

function visible(element) {
  const rect = element.getBoundingClientRect();
  const style = window.getComputedStyle(element);
  return rect.width > 0 && rect.height > 0
    && style.visibility !== 'hidden'
    && style.display !== 'none'
    && Number(style.opacity || 1) > 0;
}

function redact(value) {
  let result = String(value || '');
  for (const sensitiveValue of sensitiveValues) {
    result = result.split(sensitiveValue).join('[REDACTED]');
  }
  return result;
}

function clean(value, limit = 180) {
  return redact(value).replace(/\s+/g, ' ').trim().slice(0, limit);
}

function accessibleLabel(element) {
  const aria = element.getAttribute('aria-label');
  if (aria) return aria;
  if (element.labels && element.labels.length) {
    return [...element.labels].map(label => label.innerText || label.textContent).join(' ');
  }
  const wrappingLabel = element.closest('label');
  if (wrappingLabel) return wrappingLabel.innerText || wrappingLabel.textContent || '';
  const formItem = element.closest(
    'nz-form-item,tc-form-item,.ant-form-item,.el-form-item,.form-item'
  );
  if (!formItem) return '';
  const label = formItem.querySelector(
    'label,.ant-form-item-label,.el-form-item__label,.form-label'
  );
  return label ? label.innerText || label.textContent || '' : '';
}

function cssHint(element) {
  if (element.id) {
    return '#' + CSS.escape(element.id);
  }
  const name = element.getAttribute('name');
  if (name) {
    return element.tagName.toLowerCase() + '[name="' + CSS.escape(name) + '"]';
  }
  const testId = element.getAttribute('data-testid');
  if (testId) {
    return '[data-testid="' + CSS.escape(testId) + '"]';
  }
  const formControlName = element.getAttribute('formcontrolname');
  if (formControlName) {
    return element.tagName.toLowerCase() + '[formcontrolname="'
      + CSS.escape(formControlName) + '"]';
  }
  const ariaLabel = element.getAttribute('aria-label');
  if (ariaLabel) {
    return element.tagName.toLowerCase() + '[aria-label="'
      + CSS.escape(ariaLabel) + '"]';
  }
  return element.tagName.toLowerCase();
}

function booleanState(element, property, ariaName) {
  if (property in element && typeof element[property] === 'boolean') {
    return Boolean(element[property]);
  }
  const ariaValue = element.getAttribute(ariaName);
  if (ariaValue === 'true') return true;
  if (ariaValue === 'false') return false;
  return null;
}

function hitTestable(element, rect) {
  if (rect.width <= 0 || rect.height <= 0) return false;
  const x = Math.max(0, Math.min(window.innerWidth - 1, rect.left + rect.width / 2));
  const y = Math.max(0, Math.min(window.innerHeight - 1, rect.top + rect.height / 2));
  const hit = element.getRootNode().elementFromPoint
    ? element.getRootNode().elementFromPoint(x, y)
    : document.elementFromPoint(x, y);
  return Boolean(hit && (hit === element || element.contains(hit) || hit.contains(element)));
}

function collectRoots(root, context, roots) {
  roots.push({root, context});
  for (const host of root.querySelectorAll('*')) {
    if (!host.shadowRoot) continue;
    collectRoots(
      host.shadowRoot,
      context.concat([{kind: 'shadow', css: cssHint(host)}]),
      roots
    );
  }
}

const roots = [];
collectRoots(document, baseContext, roots);
for (const entry of roots) {
  for (const element of entry.root.querySelectorAll('[data-test-agent-id]')) {
    element.removeAttribute('data-test-agent-id');
  }
}

const candidates = [];
const seen = new Set();
for (const entry of roots) {
  for (const element of entry.root.querySelectorAll(selector)) {
    if (seen.has(element)) continue;
    seen.add(element);
    candidates.push({element, context: entry.context});
  }
}

function priority(candidate) {
  const element = candidate.element;
  const rect = element.getBoundingClientRect();
  const inViewport = rect.bottom > 0 && rect.right > 0
    && rect.top < window.innerHeight && rect.left < window.innerWidth;
  const inLayer = Boolean(element.closest(
    '[role="dialog"],.ant-drawer-open,.cdk-overlay-pane,[role="listbox"],'
    + '[role="menu"],.el-popper,.van-popup'
  ));
  const focused = document.activeElement === element;
  return (inLayer ? 1000 : 0) + (focused ? 500 : 0) + (inViewport ? 100 : 0);
}
candidates.sort((left, right) => priority(right) - priority(left));

const elements = [];
let eligibleCount = 0;
const layerIds = new Map();
let layerCounter = 0;
function layerIdFor(element) {
  const layer = element.closest(
    '[role="dialog"],.ant-drawer-open,.cdk-overlay-pane,[role="listbox"],'
    + '[role="menu"],.el-popper,.van-popup'
  );
  if (!layer) return '';
  if (!layerIds.has(layer)) {
    layerIds.set(layer, layer.id || ('layer-' + String(layerCounter++)));
  }
  return layerIds.get(layer);
}
for (const candidate of candidates) {
  const element = candidate.element;
  const inputType = (element.getAttribute('type') || '').toLowerCase();
  const hiddenFile = inputType === 'file';
  if (!visible(element) && !hiddenFile) {
    continue;
  }
  eligibleCount += 1;
  if (elements.length >= maxElements) continue;
  const markId = markOffset + elements.length;
  element.setAttribute('data-test-agent-id', String(markId));
  const rect = element.getBoundingClientRect();
  const isSecret = inputType && inputType.toLowerCase() === 'password';
  const canExposeValue = ['button', 'submit', 'reset'].includes(inputType);
  const currentValue = String(element.value || '');
  const containsSensitiveValue = [...sensitiveValues].some(
    value => currentValue.includes(value)
  );
  elements.push({
    mark_id: markId,
    tag: element.tagName.toLowerCase(),
    role: element.getAttribute('role'),
    text: (isSecret || containsSensitiveValue)
      ? '[REDACTED]'
      : clean(element.innerText || (canExposeValue ? currentValue : '')),
    aria_label: clean(element.getAttribute('aria-label')),
    label: clean(accessibleLabel(element)),
    placeholder: clean(element.getAttribute('placeholder')),
    name: clean(element.getAttribute('name')),
    test_id: clean(
      element.getAttribute('data-testid')
      || element.getAttribute('data-test')
      || element.getAttribute('data-cy')
    ),
    title: clean(element.getAttribute('title')),
    class_name: clean(element.getAttribute('class'), 300),
    value: (isSecret || containsSensitiveValue) ? '[REDACTED]' : clean(currentValue, 500),
    input_type: inputType,
    checked: booleanState(element, 'checked', 'aria-checked'),
    selected: booleanState(element, 'selected', 'aria-selected'),
    expanded: booleanState(element, 'expanded', 'aria-expanded'),
    disabled: Boolean(element.disabled || element.getAttribute('aria-disabled') === 'true'),
    readonly: Boolean(element.readOnly || element.getAttribute('aria-readonly') === 'true'),
    focused: document.activeElement === element,
    editable: Boolean(
      ['input', 'textarea', 'select'].includes(element.tagName.toLowerCase())
      || element.isContentEditable
    ),
    hit_testable: visible(element) && hitTestable(element, rect),
    aria_controls: clean(
      element.getAttribute('aria-controls') || element.getAttribute('aria-owns')
    ),
    layer_id: clean(layerIdFor(element)),
    context: candidate.context,
    bounds: {
      x: rect.x + offsetX,
      y: rect.y + offsetY,
      width: rect.width,
      height: rect.height
    },
    css_hint: cssHint(element)
  });
}

const layerSelector = [
  '[role="dialog"]', '.ant-drawer-open', '[role="listbox"]', '[role="menu"]',
  '.ant-select-dropdown:not(.ant-select-dropdown-hidden)',
  '.el-popper:not([style*="display: none"])', '.van-popup'
].join(',');
const rawLayers = [...document.querySelectorAll(layerSelector)]
  .filter(visible)
  .map((element, index) => {
    const style = window.getComputedStyle(element);
    const role = element.getAttribute('role') || '';
    const className = String(element.className || '');
    let kind = 'other';
    if (role === 'dialog' || className.includes('modal')) kind = 'dialog';
    else if (className.includes('drawer')) kind = 'drawer';
    else if (role === 'listbox' || className.includes('select-dropdown')) kind = 'listbox';
    else if (role === 'menu') kind = 'menu';
    else if (className.includes('tooltip')) kind = 'tooltip';
    else if (className.includes('popover') || className.includes('popper')) kind = 'popover';
    return {
      id: layerIdFor(element) || element.id || ('layer-' + index),
      kind,
      text: clean(element.innerText, 500),
      z_index: Number.parseInt(style.zIndex || '0', 10) || 0,
      topmost: false,
      css_hint: cssHint(element),
      context: baseContext,
    };
  })
  .sort((left, right) => right.z_index - left.z_index);
if (rawLayers.length) rawLayers[0].topmost = true;

return {
  url: redact(window.location.href),
  title: clean(document.title || '', 300),
  viewport: {
    width: window.innerWidth,
    height: window.innerHeight,
    device_pixel_ratio: window.devicePixelRatio || 1
  },
  page_text: clean(document.body ? document.body.innerText : '', 5000),
  elements,
  layers: rawLayers,
  truncated: eligibleCount > elements.length,
  context_count: roots.length
};
"""

_MASK_SENSITIVE_INPUTS_SCRIPT = r"""
const sensitiveValues = (arguments[0] || []).filter(Boolean);
const allowedHosts = new Set((arguments[1] || []).map(value => String(value).toLowerCase()));
window.__testAgentMaskedInputs = [];
window.__testAgentMaskedTextNodes = [];
window.__testAgentMaskedFrames = [];

function collectRoots(root, roots) {
  roots.push(root);
  for (const host of root.querySelectorAll('*')) {
    if (host.shadowRoot) collectRoots(host.shadowRoot, roots);
  }
}

const roots = [];
collectRoots(document, roots);
for (const root of roots) {
  for (const frame of root.querySelectorAll('iframe, frame')) {
    let hostname = '';
    try {
      hostname = new URL(frame.getAttribute('src') || '', window.location.href)
        .hostname.toLowerCase();
    } catch (_) {
      hostname = '';
    }
    const allowed = !hostname || allowedHosts.size === 0 || [...allowedHosts].some(
      host => hostname === host || hostname.endsWith('.' + host)
    );
    if (!allowed) {
      window.__testAgentMaskedFrames.push({
        element: frame,
        visibility: frame.style.visibility,
      });
      frame.style.visibility = 'hidden';
    }
  }
  for (const element of root.querySelectorAll('input, textarea')) {
    const value = String(element.value || '');
    if (!value || !sensitiveValues.some(secret => value.includes(secret))) {
      continue;
    }
    window.__testAgentMaskedInputs.push({
      element,
      value: element.value,
    });
    element.value = '••••••';
  }

  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  let node = walker.nextNode();
  while (node) {
    const parentTag = node.parentElement ? node.parentElement.tagName : '';
    if (!['SCRIPT', 'STYLE', 'NOSCRIPT'].includes(parentTag)) {
      const original = String(node.nodeValue || '');
      let masked = original;
      for (const secret of sensitiveValues) {
        masked = masked.split(secret).join('[REDACTED]');
      }
      if (masked !== original) {
        window.__testAgentMaskedTextNodes.push({node, original});
        node.nodeValue = masked;
      }
    }
    node = walker.nextNode();
  }
}
return window.__testAgentMaskedInputs.length
  + window.__testAgentMaskedTextNodes.length
  + window.__testAgentMaskedFrames.length;
"""

_RESTORE_SENSITIVE_INPUTS_SCRIPT = r"""
for (const entry of (window.__testAgentMaskedInputs || [])) {
  entry.element.value = entry.value;
}
for (const entry of (window.__testAgentMaskedTextNodes || [])) {
  entry.node.nodeValue = entry.original;
}
for (const entry of (window.__testAgentMaskedFrames || [])) {
  entry.element.style.visibility = entry.visibility;
}
window.__testAgentMaskedInputs = [];
window.__testAgentMaskedTextNodes = [];
window.__testAgentMaskedFrames = [];
"""


class BrowserController(Protocol):
    @property
    def current_url(self) -> str: ...

    def start(self) -> None: ...

    def close(self) -> None: ...

    def configure_allowed_hosts(self, allowed_hosts: set[str]) -> None: ...

    def navigate(self, url: str) -> dict[str, Any]: ...

    def capture_snapshot(
        self,
        max_elements: int,
        sensitive_values: list[str] | None = None,
    ) -> PageSnapshot: ...

    def save_screenshot(
        self,
        path: Path,
        sensitive_values: list[str] | None = None,
    ) -> None: ...

    def click(self, target: ElementTarget) -> dict[str, Any]: ...

    def type_text(
        self, target: ElementTarget, text: str, clear_first: bool
    ) -> dict[str, Any]: ...

    def set_text(
        self,
        target: ElementTarget,
        text: str,
        mode: str,
        commit: str,
    ) -> dict[str, Any]: ...

    def set_checked(
        self,
        target: ElementTarget,
        checked: bool,
    ) -> dict[str, Any]: ...

    def select_radio(self, target: ElementTarget) -> dict[str, Any]: ...

    def select_option(
        self,
        target: ElementTarget,
        option_text: str | None = None,
        option_value: str | None = None,
        option_index: int = 0,
        keep_existing: bool = True,
        mode: str = "replace",
        search_text: str | None = None,
        confirm: bool = False,
        adapter: str = "auto",
        max_scrolls: int = 12,
        timeout_seconds: float = 15.0,
    ) -> dict[str, Any]: ...

    def start_outbound_call(self, target: ElementTarget) -> dict[str, Any]: ...

    def press(self, key: str) -> dict[str, Any]: ...

    def key(
        self,
        target: ElementTarget,
        key: str,
        modifiers: list[str],
        repeat: int,
    ) -> dict[str, Any]: ...

    def submit(self, target: ElementTarget, method: str) -> dict[str, Any]: ...

    def scroll(self, direction: str, amount: int) -> dict[str, Any]: ...

    def scroll_until(
        self,
        target: ElementTarget,
        container: ElementTarget | None,
        direction: str,
        amount: int,
        max_steps: int,
    ) -> dict[str, Any]: ...

    def choose_path(
        self,
        target: ElementTarget,
        path: list[str],
        operation: str,
        timeout_seconds: float,
    ) -> dict[str, Any]: ...

    def set_datetime(
        self,
        target: ElementTarget,
        value: str,
        end_value: str | None,
        picker: str,
        timezone: str | None,
    ) -> dict[str, Any]: ...

    def upload_files(
        self,
        target: ElementTarget,
        paths: list[Path],
        confirm: bool,
        success_text: str | None,
        require_queue_entry: bool,
        timeout_seconds: float,
    ) -> dict[str, Any]: ...

    def set_contenteditable(
        self,
        target: ElementTarget,
        content: str,
        mode: str,
    ) -> dict[str, Any]: ...

    def set_rich_text(
        self,
        target: ElementTarget,
        content: str,
        mode: str,
    ) -> dict[str, Any]: ...

    def compose_chat(
        self,
        target: ElementTarget,
        message: str,
    ) -> dict[str, Any]: ...

    def send_chat(
        self,
        composer: ElementTarget,
        send_button: ElementTarget,
    ) -> dict[str, Any]: ...

    def hover(self, target: ElementTarget) -> dict[str, Any]: ...

    def context_click(self, target: ElementTarget) -> dict[str, Any]: ...

    def double_click(self, target: ElementTarget) -> dict[str, Any]: ...

    def drag_drop(
        self,
        source: ElementTarget,
        target: ElementTarget,
        position: str,
        verify: bool,
    ) -> dict[str, Any]: ...

    def grid_cell(
        self,
        table: ElementTarget,
        row_text: str | None,
        row_key: str | None,
        row_key_attribute: str,
        column: str,
        operation: str,
        value: str | None,
        max_scrolls: int,
    ) -> dict[str, Any]: ...

    def assert_condition(
        self,
        condition: str,
        expected_value: str,
        target: ElementTarget | None,
        attribute: str | None,
        row_text: str | None,
        row_key: str | None,
        row_key_attribute: str,
        column: str | None,
        timeout_seconds: float,
        stable_for_ms: int,
    ) -> dict[str, Any]: ...


class SeleniumBrowser:
    """Thin Selenium wrapper with deterministic target resolution."""

    def __init__(self, settings: AgentSettings) -> None:
        self._settings = settings
        self._driver: WebDriver | None = None
        self._last_snapshot_id: str | None = None
        self._allowed_hosts: set[str] = set()
        self._mark_contexts: dict[int, list[ContextStep]] = {}

    @property
    def driver(self) -> WebDriver:
        if self._driver is None:
            raise RuntimeError("浏览器尚未启动")
        return self._driver

    @property
    def current_url(self) -> str:
        return self.driver.current_url

    def start(self) -> None:
        if self._driver is not None:
            return

        if self._settings.browser == "chrome":
            chrome_options = webdriver.ChromeOptions()
            if self._settings.headless:
                chrome_options.add_argument("--headless=new")
            chrome_options.add_argument("--window-size=1440,1000")
            chrome_options.add_argument("--disable-dev-shm-usage")
            chrome_service = (
                ChromeService(executable_path=str(self._settings.browser_driver_path))
                if self._settings.browser_driver_path
                else ChromeService()
            )
            self._driver = webdriver.Chrome(
                service=chrome_service,
                options=chrome_options,
            )
        elif self._settings.browser == "firefox":
            firefox_options = webdriver.FirefoxOptions()
            if self._settings.headless:
                firefox_options.add_argument("-headless")
            firefox_service = (
                FirefoxService(executable_path=str(self._settings.browser_driver_path))
                if self._settings.browser_driver_path
                else FirefoxService()
            )
            self._driver = webdriver.Firefox(
                service=firefox_service,
                options=firefox_options,
            )
            self._driver.set_window_size(1440, 1000)
        elif self._settings.browser == "edge":
            edge_options = webdriver.EdgeOptions()
            if self._settings.headless:
                edge_options.add_argument("--headless=new")
            edge_options.add_argument("--window-size=1440,1000")
            edge_service = (
                EdgeService(executable_path=str(self._settings.browser_driver_path))
                if self._settings.browser_driver_path
                else EdgeService()
            )
            self._driver = webdriver.Edge(
                service=edge_service,
                options=edge_options,
            )
        else:
            raise ValueError(f"不支持的浏览器：{self._settings.browser}")

        self.driver.set_page_load_timeout(self._settings.page_load_timeout_seconds)

    def close(self) -> None:
        if self._driver is not None:
            self._driver.quit()
            self._driver = None

    def configure_allowed_hosts(self, allowed_hosts: set[str]) -> None:
        self._allowed_hosts = {host.lower().strip(".") for host in allowed_hosts}

    def navigate(self, url: str) -> dict[str, Any]:
        self.driver.get(url)
        return {"url": self.driver.current_url, "title": self.driver.title}

    def capture_snapshot(
        self,
        max_elements: int,
        sensitive_values: list[str] | None = None,
    ) -> PageSnapshot:
        reset_context(self.driver)
        sensitive = sensitive_values or []
        raw = self.driver.execute_script(
            _DOM_SNAPSHOT_SCRIPT,
            max_elements,
            sensitive,
            [],
            0,
            0,
            0,
        )
        if not isinstance(raw, dict):
            raise RuntimeError("DOM 快照脚本返回了无效数据")
        raw_elements = raw.get("elements")
        if not isinstance(raw_elements, list):
            raise RuntimeError("DOM 快照缺少 elements")
        raw_layers = raw.get("layers")
        if not isinstance(raw_layers, list):
            raw_layers = []

        remaining = max(0, max_elements - len(raw_elements))
        context_count = int(raw.get("context_count") or 1)
        truncated = bool(raw.get("truncated"))
        if remaining:
            frame_elements, frame_layers, frame_contexts, frame_truncated = (
                self._capture_frame_contexts(
                    sensitive,
                    remaining,
                    mark_offset=len(raw_elements),
                )
            )
            raw_elements.extend(frame_elements)
            raw_layers.extend(frame_layers)
            context_count += frame_contexts
            truncated = truncated or frame_truncated
        elif any(
            frame.is_displayed()
            for frame in self.driver.find_elements(
                By.CSS_SELECTOR,
                "iframe,frame",
            )
        ):
            truncated = True
        raw["elements"] = raw_elements[:max_elements]
        raw["layers"] = raw_layers
        raw["truncated"] = truncated or len(raw_elements) > max_elements
        raw["context_count"] = context_count
        raw["snapshot_id"] = datetime.now(UTC).strftime("%Y%m%d%H%M%S%f")
        reset_context(self.driver)
        snapshot = PageSnapshot.model_validate(raw)
        self._last_snapshot_id = snapshot.snapshot_id
        self._mark_contexts = {
            element.mark_id: element.context for element in snapshot.elements
        }
        return snapshot

    def _capture_frame_contexts(
        self,
        sensitive_values: list[str],
        remaining: int,
        *,
        mark_offset: int,
        parent_context: list[ContextStep] | None = None,
        offset_x: float = 0,
        offset_y: float = 0,
        depth: int = 0,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int, bool]:
        if depth >= 5 or remaining <= 0:
            return [], [], 0, depth >= 5

        elements: list[dict[str, Any]] = []
        layers: list[dict[str, Any]] = []
        contexts = 0
        truncated = False
        frames = self.driver.find_elements(By.CSS_SELECTOR, "iframe,frame")
        for index, frame in enumerate(frames):
            if len(elements) >= remaining:
                truncated = True
                break
            switched = False
            try:
                if not frame.is_displayed():
                    continue
                source = frame.get_attribute("src") or ""
                if source and not self._is_frame_url_allowed(source):
                    continue
                rect = frame.rect
                step = ContextStep(
                    kind="frame",
                    css=self._frame_css(frame, index),
                )
                context = [*(parent_context or []), step]
                self.driver.switch_to.frame(frame)
                switched = True
                raw = self.driver.execute_script(
                    _DOM_SNAPSHOT_SCRIPT,
                    remaining - len(elements),
                    sensitive_values,
                    [item.model_dump() for item in context],
                    offset_x + float(rect.get("x", 0)),
                    offset_y + float(rect.get("y", 0)),
                    mark_offset + len(elements),
                )
                if isinstance(raw, dict):
                    current_elements = raw.get("elements")
                    current_layers = raw.get("layers")
                    if isinstance(current_elements, list):
                        elements.extend(current_elements)
                    if isinstance(current_layers, list):
                        layers.extend(current_layers)
                    contexts += int(raw.get("context_count") or 1)
                    truncated = truncated or bool(raw.get("truncated"))
                nested = self._capture_frame_contexts(
                    sensitive_values,
                    remaining - len(elements),
                    mark_offset=mark_offset + len(elements),
                    parent_context=context,
                    offset_x=offset_x + float(rect.get("x", 0)),
                    offset_y=offset_y + float(rect.get("y", 0)),
                    depth=depth + 1,
                )
                elements.extend(nested[0])
                layers.extend(nested[1])
                contexts += nested[2]
                truncated = truncated or nested[3]
            except WebDriverException:
                truncated = True
                continue
            finally:
                if switched:
                    with suppress(WebDriverException, AttributeError):
                        self.driver.switch_to.parent_frame()
        return elements, layers, contexts, truncated

    def _is_frame_url_allowed(self, source: str) -> bool:
        if not self._allowed_hosts:
            return True
        absolute = urljoin(self.driver.current_url, source)
        hostname = (urlparse(absolute).hostname or "").lower().strip(".")
        return any(
            hostname == host or hostname.endswith(f".{host}")
            for host in self._allowed_hosts
        )

    @staticmethod
    def _frame_css(frame: WebElement, index: int) -> str:
        frame_id = frame.get_attribute("id")
        if frame_id:
            escaped = frame_id.replace("\\", "\\\\").replace('"', '\\"')
            return f'iframe[id="{escaped}"],frame[id="{escaped}"]'
        name = frame.get_attribute("name")
        if name:
            escaped = name.replace("\\", "\\\\").replace('"', '\\"')
            return f'iframe[name="{escaped}"],frame[name="{escaped}"]'
        source = frame.get_attribute("src")
        if source:
            escaped = source.replace("\\", "\\\\").replace('"', '\\"')
            return f'iframe[src="{escaped}"],frame[src="{escaped}"]'
        return f"iframe:nth-of-type({index + 1}),frame:nth-of-type({index + 1})"

    def save_screenshot(
        self,
        path: Path,
        sensitive_values: list[str] | None = None,
    ) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._execute_script_in_frame_tree(
            _MASK_SENSITIVE_INPUTS_SCRIPT,
            sensitive_values or [],
            sorted(self._allowed_hosts),
        )
        try:
            if not self.driver.save_screenshot(str(path)):
                raise RuntimeError(f"截图保存失败：{path}")
        finally:
            self._execute_script_in_frame_tree(_RESTORE_SENSITIVE_INPUTS_SCRIPT)

    def _execute_script_in_frame_tree(
        self,
        script: str,
        *arguments: Any,
        depth: int = 0,
    ) -> None:
        if depth >= 5:
            return
        if depth == 0:
            reset_context(self.driver)
        self.driver.execute_script(script, *arguments)
        frames = self.driver.find_elements(By.CSS_SELECTOR, "iframe,frame")
        for frame in frames:
            switched = False
            try:
                source = frame.get_attribute("src") or ""
                if source and not self._is_frame_url_allowed(source):
                    continue
                self.driver.switch_to.frame(frame)
                switched = True
                self._execute_script_in_frame_tree(
                    script,
                    *arguments,
                    depth=depth + 1,
                )
            except WebDriverException as error:
                raise RuntimeError("iframe 敏感信息遮盖失败，已取消截图") from error
            finally:
                if switched:
                    with suppress(WebDriverException):
                        self.driver.switch_to.parent_frame()
        if depth == 0:
            reset_context(self.driver)

    def click(self, target: ElementTarget) -> dict[str, Any]:
        try:
            element = self._find_element(target)
            try:
                element.click()
                return {"locator": self._describe_target(target)}
            except ElementClickInterceptedException:
                if not self._is_safe_javascript_click_target(element):
                    raise
                fallback = self.driver.execute_script(
                    _CLICK_FORM_CONTROL_SCRIPT,
                    element,
                )
                if not isinstance(fallback, dict) or not fallback.get("clicked"):
                    raise
                return {
                    "locator": self._describe_target(target),
                    "click_strategy": "javascript-form-control",
                    "control_type": fallback.get("control_type"),
                    "checked": fallback.get("checked_after"),
                }
        except (TimeoutException, WebDriverException) as locator_error:
            if target.coordinates is None:
                raise RuntimeError(
                    f"元素点击失败（{self._describe_target(target)}）：{locator_error.msg}"
                ) from locator_error

        coordinates = target.coordinates
        if coordinates is None:
            raise RuntimeError("缺少可用点击坐标")
        if self._locator_candidates(target):
            raise RuntimeError("DOM 定位器存在但点击失败，禁止降级为不校验目标的坐标点击")
        if target.snapshot_id and target.snapshot_id != self._last_snapshot_id:
            raise RuntimeError("坐标来自过期页面快照，禁止点击")
        clicked = self.driver.execute_script(
            """
            const element = document.elementFromPoint(arguments[0], arguments[1]);
            if (!element) return false;
            element.click();
            return true;
            """,
            coordinates.x,
            coordinates.y,
        )
        if not clicked:
            raise RuntimeError(
                f"坐标处没有可点击元素：({coordinates.x}, {coordinates.y})"
            )
        return {"coordinates": coordinates.model_dump()}

    def type_text(
        self, target: ElementTarget, text: str, clear_first: bool
    ) -> dict[str, Any]:
        result = self.set_text(
            target,
            text,
            "replace" if clear_first else "append",
            "none",
        )
        return {
            **result,
            "characters": len(text),
        }

    def set_text(
        self,
        target: ElementTarget,
        text: str,
        mode: str,
        commit: str,
    ) -> dict[str, Any]:
        element = self._find_element(target)
        input_type = (element.get_attribute("type") or "").lower()
        if input_type == "file":
            raise PermissionError("通用 type 禁止操作文件输入，请使用 upload_files")
        if not element.is_enabled() or element.get_attribute("readonly"):
            raise RuntimeError("目标文本控件不可编辑")
        before = self._read_editable_value(element)
        if mode == "replace":
            element.click()
            element.send_keys(Keys.CONTROL, "a")
            element.send_keys(Keys.BACKSPACE)
        element.send_keys(text)
        expected_value = f"{before}{text}" if mode == "append" else text
        after = WebDriverWait(
            self.driver,
            self._settings.action_timeout_seconds,
        ).until(
            lambda _: current
            if (current := self._read_editable_value(element)) == expected_value
            else False
        )
        if commit == "enter":
            element.send_keys(Keys.ENTER)
        elif commit == "tab":
            element.send_keys(Keys.TAB)
        elif commit == "blur":
            self.driver.execute_script("arguments[0].blur();", element)
        return {
            "locator": self._describe_target(target),
            "before": before,
            "after": after,
            "mode": mode,
            "commit": commit,
        }

    def set_checked(
        self,
        target: ElementTarget,
        checked: bool,
    ) -> dict[str, Any]:
        element = self._find_element(target)
        control = self._resolve_checkable_control(element)
        if not control.is_enabled() or (
            control.get_attribute("aria-disabled") or ""
        ).lower() == "true":
            raise RuntimeError("目标状态控件已禁用")
        before = self._element_checked(control)
        if before == checked:
            return {
                "locator": self._describe_target(target),
                "checked": before,
                "changed": False,
            }
        click_target = control if control.is_displayed() else element
        click_target.click()
        WebDriverWait(
            self.driver,
            self._settings.action_timeout_seconds,
        ).until(
            lambda _: self._element_checked(control) == checked
        )
        after = self._element_checked(control)
        return {
            "locator": self._describe_target(target),
            "checked": after,
            "changed": True,
        }

    def select_radio(self, target: ElementTarget) -> dict[str, Any]:
        element = self._find_element(target)
        control = self._resolve_checkable_control(element)
        control_type = (control.get_attribute("type") or "").lower()
        role = (control.get_attribute("role") or "").lower()
        if control_type != "radio" and role != "radio":
            raise RuntimeError("select_radio 的目标不是单选控件")
        return self.set_checked(target, True)

    @staticmethod
    def _read_editable_value(element: WebElement) -> str:
        tag_name = element.tag_name.lower()
        if tag_name in {"input", "textarea", "select"}:
            return element.get_attribute("value") or ""
        return element.get_attribute("innerText") or element.text or ""

    def _resolve_checkable_control(self, element: WebElement) -> WebElement:
        tag_name = element.tag_name.lower()
        input_type = (element.get_attribute("type") or "").lower()
        role = (element.get_attribute("role") or "").lower()
        if (
            tag_name == "input"
            and input_type in {"checkbox", "radio"}
            or role in {"checkbox", "radio", "switch"}
            or "ant-switch" in (element.get_attribute("class") or "")
        ):
            return element
        with suppress(WebDriverException):
            associated = self.driver.execute_script(
                "return arguments[0].control || null;",
                element,
            )
            if isinstance(associated, WebElement):
                return associated
        candidates = element.find_elements(
            By.CSS_SELECTOR,
            'input[type="checkbox"],input[type="radio"],'
            '[role="checkbox"],[role="radio"],[role="switch"],button.ant-switch',
        )
        if len(candidates) != 1:
            raise RuntimeError(f"目标中应包含一个可勾选控件，实际 {len(candidates)} 个")
        return candidates[0]

    @staticmethod
    def _element_checked(element: WebElement) -> bool:
        selected = element.is_selected()
        aria_checked = (element.get_attribute("aria-checked") or "").lower()
        class_name = element.get_attribute("class") or ""
        return selected or aria_checked == "true" or any(
            marker in class_name
            for marker in (
                "ant-switch-checked",
                "ant-checkbox-checked",
                "ant-radio-checked",
                "is-checked",
            )
        )

    def select_option(
        self,
        target: ElementTarget,
        option_text: str | None = None,
        option_value: str | None = None,
        option_index: int = 0,
        keep_existing: bool = True,
        mode: str = "replace",
        search_text: str | None = None,
        confirm: bool = False,
        adapter: str = "auto",
        max_scrolls: int = 12,
        timeout_seconds: float = 15.0,
    ) -> dict[str, Any]:
        element = self._find_element(target)
        existing = self._read_select_value(element)
        expected_option = option_text or option_value
        if keep_existing and existing and (
            expected_option is None
            or self._selection_contains(existing, expected_option)
        ):
            return {
                "locator": self._describe_target(target),
                "selected": existing,
                "selection_strategy": "kept-existing",
            }

        if element.tag_name.lower() == "select":
            return self._select_native_option(
                element,
                target,
                option_text,
                option_value,
                option_index,
                mode,
            )
        return self._select_custom_option(
            element,
            target,
            option_text,
            option_value,
            option_index,
            keep_existing,
            mode,
            search_text,
            confirm,
            adapter,
            max_scrolls,
            timeout_seconds,
        )

    def _select_native_option(
        self,
        element: WebElement,
        target: ElementTarget,
        option_text: str | None,
        option_value: str | None,
        option_index: int,
        mode: str,
    ) -> dict[str, Any]:
        select = Select(element)
        options = [
            option
            for option in select.options
            if option.is_enabled() and self._option_label(option)
        ]
        option = self._choose_option(
            options,
            option_text,
            option_value,
            option_index,
        )
        if mode == "remove":
            if not select.is_multiple:
                raise RuntimeError("单选原生 select 不支持 remove")
            select.deselect_by_index(select.options.index(option))
        elif mode == "add":
            if not select.is_multiple:
                raise RuntimeError("单选原生 select 不支持 add")
            select.select_by_index(select.options.index(option))
        else:
            option.click()
        selected = ", ".join(
            self._option_label(item)
            for item in select.all_selected_options
            if self._option_label(item)
        )
        if not selected and mode != "remove":
            raise RuntimeError("原生下拉框选择后没有非空值")
        return {
            "locator": self._describe_target(target),
            "selected": selected,
            "selection_strategy": "native-select",
        }

    def _select_custom_option(
        self,
        element: WebElement,
        target: ElementTarget,
        option_text: str | None,
        option_value: str | None,
        option_index: int,
        keep_existing: bool,
        mode: str,
        search_text: str | None,
        confirm: bool,
        adapter: str,
        max_scrolls: int,
        timeout_seconds: float,
    ) -> dict[str, Any]:
        root = self.driver.execute_script(_CUSTOM_SELECT_ROOT_SCRIPT, element)
        if not hasattr(root, "find_elements"):
            root = element
        tag_name = str(getattr(root, "tag_name", "")).lower()
        get_attribute = getattr(root, "get_attribute", None)
        class_name = get_attribute("class") if callable(get_attribute) else ""
        class_name = class_name or ""
        family = detect_select_family(tag_name, class_name, adapter)
        requested = option_text or option_value
        existing = self._read_select_value(element)
        if (
            mode == "replace"
            and requested is not None
            and existing
            and not self._selection_contains(existing, requested)
        ):
            with suppress(WebDriverException, AttributeError):
                ActionChains(self.driver).move_to_element(root).perform()
            clear_buttons = root.find_elements(
                By.CSS_SELECTOR,
                ".ant-select-clear,.el-select__clear,.van-field__clear,"
                ".select-clear,[aria-label='clear'],[aria-label='Clear']",
            )
            for clear_button in clear_buttons:
                if clear_button.is_displayed() and clear_button.is_enabled():
                    clear_button.click()
                    break
        triggers: list[WebElement] = []
        for trigger_selector in SELECT_TRIGGER_SELECTORS[family]:
            triggers.extend(root.find_elements(By.CSS_SELECTOR, trigger_selector))
        opener = next(
            (
                trigger
                for trigger in triggers
                if not hasattr(trigger, "is_displayed") or trigger.is_displayed()
            ),
            element,
        )
        open_strategy = self._open_custom_select(root, opener)

        phase_timeout = min(2.0, max(0.25, timeout_seconds / 4))
        popup = self._find_select_popup(root, family)
        if search_text:
            search_input = self._find_select_search(root, popup)
            if search_input is None:
                raise RuntimeError(f"{family.value} 下拉框没有搜索输入框")
            search_input.clear()
            search_input.send_keys(search_text)
        options = self._wait_for_custom_options(root, family, phase_timeout)

        if not options:
            existing = self._read_select_value(element)
            if self._can_keep_selection(
                existing,
                keep_existing,
                option_text or option_value,
            ):
                return self._existing_selection_result(target, existing)
            arrows = root.find_elements(
                By.CSS_SELECTOR,
                ".ant-select-arrow",
            )
            if arrows:
                with suppress(WebDriverException):
                    arrows[0].click()
                options = self._wait_for_custom_options(root, family, phase_timeout)
            if not options and arrows:
                with suppress(WebDriverException):
                    ActionChains(self.driver).move_to_element(
                        arrows[0]
                    ).click().perform()
                options = self._wait_for_custom_options(root, family, phase_timeout)

        if not options:
            associated_options = self._associated_custom_options(element)
            if associated_options:
                associated_option = self._choose_option(
                    associated_options,
                    option_text,
                    option_value,
                    option_index,
                )
                associated_label = self._option_label(associated_option)
                selected_before = self._is_option_selected(associated_option)
                if mode == "remove" and not selected_before:
                    return {
                        "locator": self._describe_target(target),
                        "selected": self._read_select_value(element),
                        "selection_strategy": "already-removed",
                        "family": family.value,
                    }
                if mode == "add" and selected_before:
                    return {
                        "locator": self._describe_target(target),
                        "selected": self._read_select_value(element),
                        "selection_strategy": "already-added",
                        "family": family.value,
                    }
                self.driver.execute_script(
                    "arguments[0].click();",
                    associated_option,
                )
                if confirm:
                    self._confirm_select_popup(root, family)
                with suppress(TimeoutException):
                    selected_result = WebDriverWait(
                        self.driver,
                        phase_timeout,
                    ).until(
                        lambda _: self._selection_matches(
                            element,
                            associated_label,
                            mode,
                        )
                    )
                    return {
                        "locator": self._describe_target(target),
                        "selected": str(selected_result),
                        "option": associated_label,
                        "selection_strategy": "associated-option",
                        "family": family.value,
                    }

        if not options:
            inputs = root.find_elements(By.CSS_SELECTOR, "input")
            keyboard_target = inputs[0] if inputs else element
            with suppress(WebDriverException):
                keyboard_target.click()
            keyboard_target.send_keys(Keys.ENTER)
            options = self._wait_for_custom_options(root, family, phase_timeout)
            selected_after_open = self._read_select_value(element)
            if self._can_keep_selection(
                selected_after_open,
                keep_existing,
                option_text or option_value,
            ):
                return {
                    "locator": self._describe_target(target),
                    "selected": selected_after_open,
                    "selection_strategy": "keyboard-select",
                }

        if not options:
            inputs = root.find_elements(By.CSS_SELECTOR, "input")
            keyboard_target = inputs[0] if inputs else element
            keyboard_target.send_keys(Keys.ARROW_DOWN)
            options = self._wait_for_custom_options(root, family, phase_timeout)
            if not options and option_text is None and option_value is None:
                for _ in range(option_index):
                    keyboard_target.send_keys(Keys.ARROW_DOWN)
                keyboard_target.send_keys(Keys.ENTER)
                remaining_timeout = max(
                    1.0,
                    timeout_seconds - phase_timeout * 5,
                )
                try:
                    selected = WebDriverWait(
                        self.driver,
                        remaining_timeout,
                    ).until(
                        lambda _: self._read_select_value(element) or False
                    )
                except TimeoutException as error:
                    existing = self._read_select_value(element)
                    if self._can_keep_selection(
                        existing,
                        keep_existing,
                        option_text or option_value,
                    ):
                        return self._existing_selection_result(
                            target,
                            existing,
                        )
                    diagnostic = self._custom_select_diagnostic(element)
                    raise RuntimeError(
                        "下拉框选择器、箭头和键盘选择均已尝试，"
                        f"但控件仍没有选中值；诊断：{diagnostic}"
                    ) from error
                return {
                    "locator": self._describe_target(target),
                    "selected": selected,
                    "selection_strategy": "keyboard-select",
                }

        if not options and (option_text or option_value) and max_scrolls:
            options = self._scroll_select_until_option(
                root,
                family,
                option_text,
                option_value,
                max_scrolls,
                phase_timeout,
            )

        if not options:
            existing = self._read_select_value(element)
            if keep_existing and existing:
                return self._existing_selection_result(target, existing)
            diagnostic = self._custom_select_diagnostic(element)
            raise RuntimeError(
                f"下拉框中未找到指定选项：{option_text!r}；诊断：{diagnostic}"
            )

        option = self._choose_option(
            options,
            option_text,
            option_value,
            option_index,
        )
        selected_label = self._option_label(option)
        selected_before = self._is_option_selected(option)
        if mode == "remove" and not selected_before:
            return {
                "locator": self._describe_target(target),
                "selected": self._read_select_value(element),
                "selection_strategy": "already-removed",
                "family": family.value,
            }
        if mode == "add" and selected_before:
            return {
                "locator": self._describe_target(target),
                "selected": self._read_select_value(element),
                "selection_strategy": "already-added",
                "family": family.value,
            }
        try:
            option.click()
        except ElementClickInterceptedException:
            self.driver.execute_script("arguments[0].click();", option)

        if confirm:
            self._confirm_select_popup(root, family)

        try:
            selected_result = WebDriverWait(self.driver, timeout_seconds).until(
                lambda _: self._selection_matches(
                    element,
                    selected_label,
                    mode,
                )
            )
            selected = str(selected_result)
        except TimeoutException as error:
            raise RuntimeError(
                f"已点击下拉选项 {selected_label!r}，但控件未显示选中值"
            ) from error
        return {
            "locator": self._describe_target(target),
            "selected": selected,
            "option": selected_label,
            "selection_strategy": "custom-select",
            "open_strategy": open_strategy,
            "family": family.value,
        }

    def _open_custom_select(
        self,
        root: WebElement,
        opener: WebElement,
    ) -> str:
        try:
            opener.click()
            return "opener"
        except (ElementClickInterceptedException, ElementNotInteractableException):
            pass

        arrows = root.find_elements(
            By.CSS_SELECTOR,
            "nz-select-arrow,tinet-select-arrow,.ant-select-arrow,"
            ".el-select__caret,.van-field__right-icon",
        )
        for arrow in arrows:
            if not arrow.is_displayed():
                continue
            try:
                arrow.click()
                return "arrow"
            except (ElementClickInterceptedException, ElementNotInteractableException):
                with suppress(WebDriverException):
                    self.driver.execute_script("arguments[0].click();", arrow)
                    return "javascript-arrow"

        self.driver.execute_script("arguments[0].click();", opener)
        return "javascript-opener"

    @staticmethod
    def _existing_selection_result(
        target: ElementTarget,
        existing: str,
    ) -> dict[str, Any]:
        return {
            "locator": SeleniumBrowser._describe_target(target),
            "selected": existing,
            "selection_strategy": "async-existing",
        }

    def _available_custom_options(
        self,
        root: WebElement,
        family: SelectFamily,
    ) -> list[WebElement]:
        options: list[WebElement] = []
        popup = self._find_select_popup(root, family)
        if popup is None:
            return []
        scope: SearchContext = popup
        selector = joined(SELECT_OPTION_SELECTORS[family])
        for option in scope.find_elements(By.CSS_SELECTOR, selector):
            try:
                disabled = (option.get_attribute("aria-disabled") or "").lower()
                class_name = option.get_attribute("class") or ""
                if (
                    option.is_displayed()
                    and option.is_enabled()
                    and disabled != "true"
                    and "ant-select-item-option-disabled" not in class_name
                    and self._option_label(option)
                ):
                    options.append(option)
            except WebDriverException:
                continue
        return options

    def _find_select_popup(
        self,
        root: WebElement,
        family: SelectFamily,
    ) -> WebElement | None:
        selectors = SELECT_POPUP_SELECTORS[family]
        if not selectors:
            return None
        try:
            popup = self.driver.execute_script(
                _CUSTOM_SELECT_POPUP_SCRIPT,
                root,
                joined(selectors),
            )
        except WebDriverException:
            return None
        return popup if hasattr(popup, "find_elements") else None

    @staticmethod
    def _find_select_search(
        root: WebElement,
        popup: WebElement | None,
    ) -> WebElement | None:
        for scope in (root, popup):
            if scope is None:
                continue
            for selector in SELECT_SEARCH_SELECTORS:
                candidates = scope.find_elements(By.CSS_SELECTOR, selector)
                for candidate in candidates:
                    if candidate.is_displayed() and candidate.is_enabled():
                        return candidate
        return None

    def _scroll_select_until_option(
        self,
        root: WebElement,
        family: SelectFamily,
        option_text: str | None,
        option_value: str | None,
        max_scrolls: int,
        phase_timeout: float,
    ) -> list[WebElement] | None:
        popup = self._find_select_popup(root, family)
        scopes: tuple[WebElement, ...] = (
            (popup, root) if popup is not None else (root,)
        )
        scroll_container: WebElement | None = None
        for scope in scopes:
            for selector in VIRTUAL_SCROLL_SELECTORS:
                candidates = scope.find_elements(By.CSS_SELECTOR, selector)
                if candidates:
                    scroll_container = candidates[0]
                    break
            if scroll_container is not None:
                break
        if scroll_container is None:
            return None

        for _ in range(max_scrolls):
            options = self._available_custom_options(root, family)
            if self._find_option(options, option_text, option_value) is not None:
                return options
            moved = self.driver.execute_script(
                """
                const element = arguments[0];
                const before = element.scrollTop;
                element.scrollTop = Math.min(
                  element.scrollHeight,
                  before + Math.max(element.clientHeight * 0.8, 120)
                );
                element.dispatchEvent(new Event('scroll', {bubbles: true}));
                element.dispatchEvent(new WheelEvent('wheel', {deltaY: 120, bubbles: true}));
                return {before, after: element.scrollTop, max: element.scrollHeight};
                """,
                scroll_container,
            )
            if isinstance(moved, dict) and moved.get("before") == moved.get("after"):
                break
            self._wait_for_custom_options(root, family, phase_timeout)
        return self._available_custom_options(root, family) or None

    def _confirm_select_popup(
        self,
        root: WebElement,
        family: SelectFamily,
    ) -> None:
        popup = self._find_select_popup(root, family)
        if popup is None:
            raise RuntimeError("下拉框要求确认，但未找到关联弹层")
        for selector in SELECT_CONFIRM_SELECTORS:
            for candidate in popup.find_elements(By.CSS_SELECTOR, selector):
                text = self._normalize_option_text(
                    candidate.text
                    or candidate.get_attribute("aria-label")
                    or candidate.get_attribute("title")
                    or ""
                )
                if selector in {".confirm", ".van-picker__confirm"} or text in {
                    "确定",
                    "确认",
                    "完成",
                    "OK",
                    "Confirm",
                }:
                    candidate.click()
                    return
        raise RuntimeError("下拉框要求确认，但弹层中没有确定按钮")

    def _selection_matches(
        self,
        element: WebElement,
        selected_label: str,
        mode: str,
    ) -> str | bool:
        current = self._read_select_value(element)
        expected = self._normalize_option_text(selected_label)
        contains = self._selection_contains(current, expected)
        if mode == "remove":
            return current or "[removed]" if not contains else False
        if mode == "replace":
            return current if self._normalize_option_text(current) == expected else False
        return current if contains else False

    def _associated_custom_options(
        self,
        element: WebElement,
    ) -> list[WebElement]:
        raw_options = self.driver.execute_script(
            _CUSTOM_SELECT_ASSOCIATED_OPTIONS_SCRIPT,
            element,
        )
        if not isinstance(raw_options, list):
            return []
        options: list[WebElement] = []
        for option in raw_options:
            if not hasattr(option, "get_attribute"):
                continue
            try:
                disabled = (option.get_attribute("aria-disabled") or "").lower()
                class_name = option.get_attribute("class") or ""
                if (
                    option.is_enabled()
                    and disabled != "true"
                    and "ant-select-item-option-disabled" not in class_name
                    and self._option_label(option)
                ):
                    options.append(option)
            except WebDriverException:
                continue
        return options

    def _custom_select_diagnostic(self, element: WebElement) -> str:
        try:
            diagnostic = self.driver.execute_script(
                _CUSTOM_SELECT_DIAGNOSTIC_SCRIPT,
                element,
            )
        except WebDriverException as error:
            return f"diagnostic_error={str(error.msg or error)[:200]}"
        return str(diagnostic)[:1200]

    def _wait_for_custom_options(
        self,
        root: WebElement,
        family: SelectFamily,
        timeout_seconds: float,
    ) -> list[WebElement] | None:
        options: list[WebElement] | None = None
        with suppress(TimeoutException):
            options = WebDriverWait(self.driver, timeout_seconds).until(
                lambda _: self._available_custom_options(root, family) or False
            )
        return options

    @classmethod
    def _choose_option(
        cls,
        options: list[WebElement],
        option_text: str | None,
        option_value: str | None,
        option_index: int,
    ) -> WebElement:
        option = cls._find_option(options, option_text, option_value)
        if option is not None:
            return option
        if option_text or option_value:
            expected = option_text if option_text is not None else option_value
            raise RuntimeError(f"下拉框中没有可用选项：{expected!r}")
        if option_index >= len(options):
            raise RuntimeError(
                f"可用下拉选项只有 {len(options)} 个，无法选择索引 {option_index}"
            )
        return options[option_index]

    @classmethod
    def _find_option(
        cls,
        options: list[WebElement],
        option_text: str | None,
        option_value: str | None,
    ) -> WebElement | None:
        expected_text = cls._normalize_option_text(option_text or "")
        expected_value = cls._normalize_option_text(option_value or "")
        if not expected_text and not expected_value:
            return None
        for option in options:
            if expected_text and cls._option_label(option) == expected_text:
                return option
            if expected_value and cls._option_value(option) == expected_value:
                return option
        return None

    @classmethod
    def _option_value(cls, option: WebElement) -> str:
        for attribute in (
            "value",
            "data-value",
            "ng-reflect-value",
            "data-key",
        ):
            value = cls._normalize_option_text(option.get_attribute(attribute) or "")
            if value:
                return value
        return ""

    @staticmethod
    def _is_option_selected(option: WebElement) -> bool:
        aria_selected = (option.get_attribute("aria-selected") or "").lower()
        class_name = option.get_attribute("class") or ""
        return aria_selected == "true" or any(
            marker in class_name
            for marker in (
                "ant-select-item-option-selected",
                "is-selected",
                "selected",
                "active",
            )
        )

    @classmethod
    def _option_label(cls, option: WebElement) -> str:
        for value in (
            option.text,
            option.get_attribute("title"),
            option.get_attribute("aria-label"),
            option.get_attribute("value"),
            option.get_attribute("data-value"),
            option.get_attribute("ng-reflect-label"),
            option.get_attribute("ng-reflect-value"),
        ):
            normalized = cls._normalize_option_text(value or "")
            if normalized:
                return normalized
        return ""

    def _read_select_value(self, element: WebElement) -> str:
        value = self.driver.execute_script(_CUSTOM_SELECT_VALUE_SCRIPT, element)
        return self._normalize_option_text(value if isinstance(value, str) else "")

    @staticmethod
    def _normalize_option_text(value: str) -> str:
        return " ".join(value.split()).strip()

    @classmethod
    def _selection_contains(cls, current: str, expected: str) -> bool:
        normalized_expected = cls._normalize_option_text(expected)
        normalized_current = cls._normalize_option_text(current)
        if normalized_current == normalized_expected:
            return True
        return normalized_expected in {
            cls._normalize_option_text(item)
            for item in re.split(r"[,;|]", normalized_current)
            if cls._normalize_option_text(item)
        }

    @classmethod
    def _can_keep_selection(
        cls,
        existing: str,
        keep_existing: bool,
        expected: str | None,
    ) -> bool:
        return bool(
            keep_existing
            and existing
            and (expected is None or cls._selection_contains(existing, expected))
        )

    def start_outbound_call(self, target: ElementTarget) -> dict[str, Any]:
        anchor = self._find_element(target)
        raw_phone = (
            anchor.get_attribute("value")
            if anchor.tag_name.lower() in {"input", "textarea"}
            else anchor.text
        ) or ""
        phone_candidates = re.findall(r"\+?\d[\d\s-]{1,20}\d", raw_phone)
        phone_number = max(
            (
                re.sub(r"[^\d+]", "", candidate)
                for candidate in phone_candidates
            ),
            key=len,
            default="",
        )
        if not phone_number:
            raise RuntimeError("外呼目标中没有电话号码，禁止发起外呼")

        call_button = self.driver.execute_script(
            _OUTBOUND_CALL_BUTTON_SCRIPT,
            anchor,
        )
        if not hasattr(call_button, "click"):
            raise RuntimeError("外呼目标附近未找到可信的外呼按钮")
        try:
            button_tag = str(call_button.tag_name).lower()
            button_class = call_button.get_attribute("class") or ""
            button_label = (
                call_button.get_attribute("aria-label")
                or call_button.get_attribute("title")
                or call_button.get_attribute("nztype")
                or call_button.get_attribute("data-icon")
                or ""
            )
            call_button.click()
        except WebDriverException as error:
            raise RuntimeError(f"电话呼叫按钮点击失败：{error.msg}") from error

        return {
            "input_locator": self._describe_target(target),
            "target_locator": self._describe_target(target),
            "phone_characters": len(phone_number),
            "button_tag": button_tag,
            "button_class": button_class,
            "button_label": button_label,
            "click_count": 1,
        }

    def press(self, key: str) -> dict[str, Any]:
        active = self.driver.switch_to.active_element
        if active is None:
            ActionChains(self.driver).send_keys(self._key_value(key)).perform()
        else:
            active.send_keys(self._key_value(key))
        return {"key": key}

    def key(
        self,
        target: ElementTarget,
        key: str,
        modifiers: list[str],
        repeat: int,
    ) -> dict[str, Any]:
        element = self._find_element(target)
        modifier_map = {
            "CTRL": Keys.CONTROL,
            "ALT": Keys.ALT,
            "SHIFT": Keys.SHIFT,
            "META": Keys.META,
        }
        chains = ActionChains(self.driver).move_to_element(element).click()
        for modifier in modifiers:
            chains.key_down(modifier_map[modifier])
        for _ in range(repeat):
            chains.send_keys(self._key_value(key))
        for modifier in reversed(modifiers):
            chains.key_up(modifier_map[modifier])
        chains.perform()
        return {
            "locator": self._describe_target(target),
            "key": key,
            "modifiers": modifiers,
            "repeat": repeat,
        }

    def submit(self, target: ElementTarget, method: str) -> dict[str, Any]:
        element = self._find_element(target)
        tag_name = element.tag_name.lower()
        input_type = (element.get_attribute("type") or "").lower()
        chosen = method
        if chosen == "auto":
            chosen = (
                "click"
                if tag_name == "button" or input_type == "submit"
                else "request_submit"
            )
        if chosen == "click":
            element.click()
        elif chosen == "enter":
            element.send_keys(Keys.ENTER)
        elif chosen == "request_submit":
            submitted = self.driver.execute_script(
                """
                const element = arguments[0];
                const form = element.tagName === 'FORM' ? element : element.closest('form');
                if (!form) return false;
                form.requestSubmit();
                return true;
                """,
                element,
            )
            if not submitted:
                raise RuntimeError("提交目标不在 form 中")
        else:
            raise ValueError(f"不支持的提交方式：{method}")
        return {
            "locator": self._describe_target(target),
            "method": chosen,
        }

    def scroll(self, direction: str, amount: int) -> dict[str, Any]:
        delta = amount if direction == "down" else -amount
        positions = self.driver.execute_script(
            """
            const before = window.scrollY;
            window.scrollBy(0, arguments[0]);
            return {before, after: window.scrollY};
            """,
            delta,
        )
        return {"direction": direction, "amount": amount, "positions": positions}

    def scroll_until(
        self,
        target: ElementTarget,
        container: ElementTarget | None,
        direction: str,
        amount: int,
        max_steps: int,
    ) -> dict[str, Any]:
        delta = amount if direction == "down" else -amount
        scroll_container = self._find_element(container) if container else None
        last_position: dict[str, Any] | None = None
        for step in range(max_steps + 1):
            if self._is_target_visible(target):
                found = self._find_element(target)
                self.driver.execute_script(
                    "arguments[0].scrollIntoView({block:'center',inline:'nearest'});",
                    found,
                )
                return {
                    "found": True,
                    "steps": step,
                    "target": self._describe_target(target),
                }
            if step == max_steps:
                break
            if scroll_container is None:
                moved = self.driver.execute_script(
                    """
                    const before = window.scrollY;
                    window.scrollBy(0, arguments[0]);
                    return {before, after: window.scrollY};
                    """,
                    delta,
                )
            else:
                moved = self.driver.execute_script(
                    """
                    const element = arguments[0];
                    const before = element.scrollTop;
                    element.scrollTop += arguments[1];
                    element.dispatchEvent(new Event('scroll', {bubbles: true}));
                    element.dispatchEvent(new WheelEvent(
                      'wheel', {deltaY: arguments[1], bubbles: true}
                    ));
                    return {before, after: element.scrollTop};
                    """,
                    scroll_container,
                    delta,
                )
            if isinstance(moved, dict) and moved.get("before") == moved.get("after"):
                last_position = moved
                break
            last_position = moved if isinstance(moved, dict) else None
        raise RuntimeError(
            f"滚动后仍未找到目标：{self._describe_target(target)}；"
            f"步数上限={max_steps}，最后位置={last_position}"
        )

    def choose_path(
        self,
        target: ElementTarget,
        path: list[str],
        operation: str,
        timeout_seconds: float,
    ) -> dict[str, Any]:
        self._find_element(target).click()
        selected: list[str] = []
        previous_node: WebElement | None = None
        for index, label in enumerate(path):
            node = self._wait_for_path_node(
                label,
                timeout_seconds,
                previous_node,
            )
            is_last = index == len(path) - 1
            if is_last and operation in {"check", "uncheck"}:
                container = self._closest_tree_node(node)
                checkbox = next(
                    iter(
                        container.find_elements(
                            By.CSS_SELECTOR,
                            "nz-tree-node-checkbox,.ant-tree-checkbox,"
                            "input[type='checkbox'],[role='checkbox']",
                        )
                    ),
                    None,
                )
                if checkbox is None:
                    raise RuntimeError(f"树节点没有复选框：{label}")
                desired = operation == "check"
                if self._element_checked(checkbox) != desired:
                    checkbox.click()
                if self._element_checked(checkbox) != desired:
                    raise RuntimeError(f"树节点勾选状态未生效：{label}")
            elif not is_last or operation == "expand":
                self._expand_tree_node(node)
            else:
                node.click()
            selected.append(label)
            previous_node = node
        return {
            "path": selected,
            "operation": operation,
            "locator": self._describe_target(target),
        }

    def set_datetime(
        self,
        target: ElementTarget,
        value: str,
        end_value: str | None,
        picker: str,
        timezone: str | None,
    ) -> dict[str, Any]:
        element = self._find_element(target)
        inputs = (
            [element]
            if element.tag_name.lower() == "input"
            else element.find_elements(By.CSS_SELECTOR, "input")
        )
        values = [value, *([end_value] if end_value else [])]
        editable = len(inputs) >= len(values) and all(
            not input_element.get_attribute("readonly") for input_element in inputs
        )
        if editable:
            for input_element, desired in zip(inputs, values, strict=False):
                rendered = self._input_value_for_iso(
                    input_element,
                    desired,
                    picker,
                )
                input_type = (input_element.get_attribute("type") or "").lower()
                if input_type in {
                    "date",
                    "time",
                    "datetime-local",
                    "month",
                    "week",
                }:
                    self.driver.execute_script(
                        """
                        const input = arguments[0];
                        input.value = arguments[1];
                        input.dispatchEvent(new Event('input', {bubbles: true}));
                        input.dispatchEvent(new Event('change', {bubbles: true}));
                        input.blur();
                        """,
                        input_element,
                        rendered,
                    )
                else:
                    input_element.click()
                    input_element.send_keys(Keys.CONTROL, "a")
                    input_element.send_keys(rendered)
                    input_element.send_keys(Keys.ENTER)
        else:
            element.click()
            for desired in values:
                self._select_picker_value(desired, picker)
        current_values = [
            input_element.get_attribute("value") or "" for input_element in inputs
        ]
        if not any(current_values):
            raise RuntimeError("日期时间选择后输入框仍为空")
        for desired, current in zip(values, current_values, strict=False):
            if not self._display_matches_iso(current, desired):
                raise RuntimeError(
                    f"日期时间最终值不匹配：期望 {desired!r}，实际 {current!r}"
                )
        return {
            "locator": self._describe_target(target),
            "value": value,
            "end_value": end_value,
            "display_values": current_values,
            "picker": picker,
            "timezone": timezone,
        }

    def upload_files(
        self,
        target: ElementTarget,
        paths: list[Path],
        confirm: bool,
        success_text: str | None,
        require_queue_entry: bool,
        timeout_seconds: float,
    ) -> dict[str, Any]:
        element = self._find_present_element(target)
        if (
            element.tag_name.lower() != "input"
            or (element.get_attribute("type") or "").lower() != "file"
        ):
            file_inputs = element.find_elements(By.CSS_SELECTOR, 'input[type="file"]')
            if len(file_inputs) != 1:
                raise RuntimeError(
                    f"上传目标内应有一个文件输入，实际 {len(file_inputs)} 个"
                )
            element = file_inputs[0]
        element.send_keys("\n".join(str(path) for path in paths))
        WebDriverWait(self.driver, timeout_seconds).until(
            lambda _: self.driver.execute_script(
                "return arguments[0].files ? arguments[0].files.length : 0;",
                element,
            )
            == len(paths)
        )
        if confirm:
            self._click_visible_button({"确定", "上传", "导入", "完成"})
        if require_queue_entry:
            expected_names = {path.name for path in paths}
            WebDriverWait(self.driver, timeout_seconds).until(
                lambda _: self._upload_queue_contains(expected_names)
            )
        stable_since: float | None = None

        def upload_stable(_: WebDriver) -> bool:
            nonlocal stable_since
            if self._upload_in_progress():
                stable_since = None
                return False
            stable_since = stable_since or time.monotonic()
            return time.monotonic() - stable_since >= 0.5

        WebDriverWait(self.driver, timeout_seconds).until(upload_stable)
        if success_text:
            WebDriverWait(self.driver, timeout_seconds).until(
                lambda _: success_text
                in self.driver.find_element(By.TAG_NAME, "body").text
            )
        return {
            "locator": self._describe_target(target),
            "files": [path.name for path in paths],
            "count": len(paths),
            "confirmed": confirm,
            "success_text": success_text,
        }

    def set_contenteditable(
        self,
        target: ElementTarget,
        content: str,
        mode: str,
    ) -> dict[str, Any]:
        element = self._find_element(target)
        if (element.get_attribute("contenteditable") or "").lower() != "true":
            candidates = element.find_elements(
                By.CSS_SELECTOR,
                "[contenteditable='true']",
            )
            if len(candidates) != 1:
                raise RuntimeError(
                    f"目标内应有一个 contenteditable，实际 {len(candidates)} 个"
                )
            element = candidates[0]
        before = element.get_attribute("innerText") or element.text or ""
        expected_content = f"{before}{content}" if mode == "append" else content
        self.driver.execute_script(
            """
            const element = arguments[0];
            const content = arguments[1];
            const mode = arguments[2];
            element.focus();
            const before = element.innerText || '';
            const value = mode === 'append' ? before + content : content;
            element.dispatchEvent(new InputEvent('beforeinput', {
              bubbles: true,
              cancelable: true,
              inputType: 'insertText',
              data: content
            }));
            element.textContent = value;
            element.dispatchEvent(new InputEvent('input', {
              bubbles: true,
              inputType: 'insertText',
              data: content
            }));
            element.dispatchEvent(new Event('change', {bubbles: true}));
            """,
            element,
            content,
            mode,
        )
        after = WebDriverWait(
            self.driver,
            self._settings.action_timeout_seconds,
        ).until(
            lambda _: current
            if (
                current := element.get_attribute("innerText")
                or element.text
                or ""
            )
            == expected_content
            else False
        )
        self.driver.execute_script("arguments[0].blur();", element)
        return {
            "locator": self._describe_target(target),
            "before": before,
            "after": after,
            "mode": mode,
        }

    def set_rich_text(
        self,
        target: ElementTarget,
        content: str,
        mode: str,
    ) -> dict[str, Any]:
        host = self._find_element(target)
        tiny_mce_set = self.driver.execute_script(
            """
            const host = arguments[0];
            const content = arguments[1];
            const mode = arguments[2];
            const tiny = window.tinymce;
            if (!tiny || typeof tiny.get !== 'function') return false;
            const candidateIds = [
              host.id,
              host.getAttribute && host.getAttribute('data-editor-id'),
              host.querySelector && host.querySelector('textarea[id]')?.id,
              host.querySelector && host.querySelector('iframe[id$="_ifr"]')?.id
                ?.replace(/_ifr$/, '')
            ].filter(Boolean);
            const editor = candidateIds.map(id => tiny.get(id)).find(Boolean)
              || (tiny.activeEditor && host.contains(tiny.activeEditor.getElement())
                ? tiny.activeEditor : null);
            if (!editor) return false;
            let value = content;
            if (mode === 'text') {
              const wrapper = document.createElement('div');
              wrapper.textContent = content;
              value = wrapper.innerHTML;
            }
            editor.setContent(value);
            editor.fire('input');
            editor.fire('change');
            editor.save();
            return true;
            """,
            host,
            content,
            mode,
        )
        if tiny_mce_set:
            return {
                "locator": self._describe_target(target),
                "mode": mode,
                "characters": len(content),
                "editor": "tinymce-api",
            }
        code_mirror = self.driver.execute_script(
            """
            const element = arguments[0];
            const root = element.closest('.CodeMirror') || element.querySelector('.CodeMirror');
            return root && root.CodeMirror ? root : null;
            """,
            host,
        )
        if code_mirror is not None:
            self.driver.execute_script(
                """
                arguments[0].CodeMirror.setValue(arguments[1]);
                arguments[0].CodeMirror.save();
                """,
                code_mirror,
                content,
            )
            return {
                "locator": self._describe_target(target),
                "mode": mode,
                "characters": len(content),
                "editor": "codemirror",
            }
        editor = self._resolve_rich_text_editor(host)
        editor_tag = editor.tag_name.lower()
        if editor_tag in {"textarea", "input"}:
            self.driver.execute_script(
                """
                const element = arguments[0];
                element.value = arguments[1];
                element.dispatchEvent(new InputEvent('input', {
                  bubbles: true,
                  inputType: 'insertText',
                  data: arguments[1]
                }));
                element.dispatchEvent(new Event('change', {bubbles: true}));
                element.blur();
                """,
                editor,
                content,
            )
        elif mode == "html":
            self.driver.execute_script(
                """
                arguments[0].innerHTML = arguments[1];
                arguments[0].dispatchEvent(new InputEvent('input', {bubbles: true}));
                arguments[0].dispatchEvent(new Event('change', {bubbles: true}));
                arguments[0].blur();
                """,
                editor,
                content,
            )
        else:
            editor.click()
            editor.send_keys(Keys.CONTROL, "a")
            editor.send_keys(Keys.BACKSPACE)
            editor.send_keys(content)
            self.driver.execute_script("arguments[0].blur();", editor)
        after = (
            editor.get_attribute("value")
            if editor_tag in {"textarea", "input"}
            else editor.get_attribute("innerHTML")
            if mode == "html"
            else editor.get_attribute("innerText") or editor.text
        )
        if content not in (after or ""):
            raise RuntimeError("富文本内容写入后验证失败")
        return {
            "locator": self._describe_target(target),
            "mode": mode,
            "characters": len(content),
            "editor": "rich-text",
        }

    def compose_chat(
        self,
        target: ElementTarget,
        message: str,
    ) -> dict[str, Any]:
        element = self._find_element(target)
        if element.tag_name.lower() in {"input", "textarea"}:
            result = self.set_text(target, message, "replace", "none")
        else:
            result = self.set_contenteditable(
                target,
                message,
                "replace",
            )
        return {**result, "composed": True}

    def send_chat(
        self,
        composer: ElementTarget,
        send_button: ElementTarget,
    ) -> dict[str, Any]:
        composer_element = self._find_element(composer)
        content = self._read_editable_value(composer_element).strip()
        if not content:
            raise RuntimeError("聊天输入框为空，禁止发送")
        button = self._find_element(send_button)
        if not button.is_enabled() or (
            button.get_attribute("aria-disabled") or ""
        ).lower() == "true":
            raise RuntimeError("聊天发送按钮不可用")
        button.click()
        return {
            "composer": self._describe_target(composer),
            "send_button": self._describe_target(send_button),
            "characters": len(content),
            "click_count": 1,
        }

    def hover(self, target: ElementTarget) -> dict[str, Any]:
        element = self._find_element(target)
        ActionChains(self.driver).move_to_element(element).perform()
        return {"locator": self._describe_target(target)}

    def context_click(self, target: ElementTarget) -> dict[str, Any]:
        element = self._find_element(target)
        ActionChains(self.driver).move_to_element(element).perform()
        element = self._find_element(target)
        ActionChains(self.driver).move_to_element(element).pause(
            0.05
        ).context_click().perform()
        return {"locator": self._describe_target(target)}

    def double_click(self, target: ElementTarget) -> dict[str, Any]:
        element = self._find_element(target)
        ActionChains(self.driver).move_to_element(element).perform()
        element = self._find_element(target)
        ActionChains(self.driver).move_to_element(element).pause(
            0.05
        ).double_click().perform()
        return {"locator": self._describe_target(target)}

    def drag_drop(
        self,
        source: ElementTarget,
        target: ElementTarget,
        position: str,
        verify: bool,
    ) -> dict[str, Any]:
        source_context = self._target_with_snapshot_context(source).context
        target_context = self._target_with_snapshot_context(target).context
        if source_context != target_context:
            raise RuntimeError("拖拽源和目标必须位于同一 frame/Shadow 上下文")
        source_element = self._find_element(source)
        target_element = self._find_element(target)
        before_rect = dict(source_element.rect)
        if (
            verify
            and position != "center"
            and self._drag_result_matches(
                source_element,
                target_element,
                position,
                before_rect,
            )
        ):
            return {
                "source": self._describe_target(source),
                "target": self._describe_target(target),
                "position": position,
                "verified": True,
                "changed": False,
            }
        target_height = max(float(target_element.rect.get("height", 1)), 1)
        y_offset = {
            "before": round(-target_height * 0.35),
            "inside": 0,
            "after": round(target_height * 0.35),
            "center": 0,
        }[position]
        ActionChains(self.driver).move_to_element(source_element).click_and_hold().pause(
            0.15
        ).move_by_offset(3, 3).pause(0.1).move_to_element_with_offset(
            target_element,
            0,
            y_offset,
        ).pause(0.2).release().perform()
        if verify:
            WebDriverWait(
                self.driver,
                self._settings.action_timeout_seconds,
            ).until(
                lambda _: self._drag_result_matches(
                    self._find_element(source),
                    self._find_element(target),
                    position,
                    before_rect,
                )
            )
        return {
            "source": self._describe_target(source),
            "target": self._describe_target(target),
            "position": position,
            "verified": verify,
            "changed": True,
        }

    def _drag_result_matches(
        self,
        source: WebElement,
        target: WebElement,
        position: str,
        before_rect: dict[str, Any],
    ) -> bool:
        relationship = self.driver.execute_script(
            """
            const source = arguments[0];
            const target = arguments[1];
            const relation = source.compareDocumentPosition(target);
            return {
              source_before_target: Boolean(relation & Node.DOCUMENT_POSITION_FOLLOWING),
              target_before_source: Boolean(relation & Node.DOCUMENT_POSITION_PRECEDING),
              source_inside_target: target.contains(source)
            };
            """,
            source,
            target,
        )
        if isinstance(relationship, dict):
            if position == "before":
                return bool(relationship.get("source_before_target"))
            if position == "after":
                return bool(relationship.get("target_before_source"))
            if position == "inside":
                return bool(relationship.get("source_inside_target"))
        after_rect = source.rect
        return any(
            abs(float(after_rect.get(key, 0)) - float(before_rect.get(key, 0))) > 2
            for key in ("x", "y")
        )

    def grid_cell(
        self,
        table: ElementTarget,
        row_text: str | None,
        row_key: str | None,
        row_key_attribute: str,
        column: str,
        operation: str,
        value: str | None,
        max_scrolls: int,
    ) -> dict[str, Any]:
        cell: WebElement | None = None
        diagnostic: dict[str, Any] = {}
        for scroll_index in range(max_scrolls + 1):
            table_element = self._find_element(table)
            raw = self.driver.execute_script(
                _GRID_CELL_SCRIPT,
                table_element,
                row_text,
                row_key,
                row_key_attribute,
                column,
            )
            if isinstance(raw, dict):
                diagnostic = raw
                raw_cell = raw.get("cell")
                if isinstance(raw_cell, WebElement):
                    cell = raw_cell
                    break
                if raw.get("error") not in {"row-not-found"}:
                    raise RuntimeError(f"表格语义定位失败：{raw}")
            if scroll_index == max_scrolls:
                break
            scroll_container = next(
                iter(
                    table_element.find_elements(
                        By.CSS_SELECTOR,
                        ".ant-table-body,.cdk-virtual-scroll-viewport,"
                        ".el-table__body-wrapper,.ag-body-viewport,"
                        "[role='rowgroup']",
                    )
                ),
                table_element,
            )
            moved = self.driver.execute_script(
                """
                const element = arguments[0];
                const before = element.scrollTop;
                element.scrollTop = Math.min(
                  element.scrollHeight,
                  before + Math.max(element.clientHeight * 0.8, 160)
                );
                element.dispatchEvent(new Event('scroll', {bubbles: true}));
                element.dispatchEvent(new WheelEvent('wheel', {
                  deltaY: 160,
                  bubbles: true
                }));
                return {before, after: element.scrollTop};
                """,
                scroll_container,
            )
            if isinstance(moved, dict) and moved.get("before") == moved.get("after"):
                break
        if cell is None:
            raise RuntimeError(
                f"表格滚动后仍未找到业务单元格：{diagnostic}"
            )

        if operation == "click":
            cell.click()
        elif operation == "double_click":
            ActionChains(self.driver).double_click(cell).perform()
        elif operation == "context_click":
            ActionChains(self.driver).context_click(cell).perform()
        elif operation == "hover":
            ActionChains(self.driver).move_to_element(cell).perform()
        elif operation == "set_text":
            editor = next(
                iter(
                    cell.find_elements(
                        By.CSS_SELECTOR,
                        "input,textarea,[contenteditable='true']",
                    )
                ),
                None,
            )
            if editor is None:
                cell.click()
                editor = next(
                    iter(
                        cell.find_elements(
                            By.CSS_SELECTOR,
                            "input,textarea,[contenteditable='true']",
                        )
                    ),
                    None,
                )
            if editor is None or value is None:
                raise RuntimeError("目标单元格没有可编辑控件")
            before = self._read_editable_value(editor)
            editor.send_keys(Keys.CONTROL, "a")
            editor.send_keys(Keys.BACKSPACE)
            editor.send_keys(value)
            editor.send_keys(Keys.TAB)
            if value not in self._read_editable_value(editor):
                raise RuntimeError(
                    f"表格单元格编辑未生效：原值 {before!r}，期望 {value!r}"
                )
        elif operation == "assert" and (
            value is None or value not in self._normalize_option_text(cell.text)
        ):
            raise AssertionError(
                f"表格单元格断言失败：{row_text} / {column} -> {value!r}"
            )
        return {
            "row_text": row_text,
            "row_key": row_key,
            "column": column,
            "operation": operation,
            "value": value,
            "column_index": diagnostic.get("column_index"),
            "row_matches": diagnostic.get("row_matches"),
        }

    @staticmethod
    def _key_value(key: str) -> str:
        return {
            "ENTER": Keys.ENTER,
            "TAB": Keys.TAB,
            "ESCAPE": Keys.ESCAPE,
            "SPACE": Keys.SPACE,
            "ARROW_UP": Keys.ARROW_UP,
            "ARROW_DOWN": Keys.ARROW_DOWN,
            "ARROW_LEFT": Keys.ARROW_LEFT,
            "ARROW_RIGHT": Keys.ARROW_RIGHT,
            "HOME": Keys.HOME,
            "END": Keys.END,
            "BACKSPACE": Keys.BACKSPACE,
            "DELETE": Keys.DELETE,
            "A": "a",
        }[key]

    def _wait_for_path_node(
        self,
        label: str,
        timeout_seconds: float,
        previous_node: WebElement | None = None,
    ) -> WebElement:
        selector = (
            "nz-tree-node-title,.ant-tree-node-content-wrapper,"
            ".ant-cascader-menu-item,.ant-select-tree-node-content-wrapper,"
            ".el-cascader-node,.el-tree-node__content,.node-content-wrapper,"
            "[role='treeitem'],[role='menuitemcheckbox']"
        )

        def locate(_: WebDriver) -> WebElement | bool:
            matches = []
            for candidate in self.driver.find_elements(By.CSS_SELECTOR, selector):
                title = candidate.get_attribute("title") or ""
                text = self._normalize_option_text(candidate.text)
                if candidate.is_displayed() and (
                    title == label or text == label or text.endswith(label)
                ):
                    matches.append(candidate)
            matches = [
                candidate
                for candidate in matches
                if not any(
                    candidate != other
                    and bool(
                        self.driver.execute_script(
                            "return arguments[0].contains(arguments[1]);",
                            candidate,
                            other,
                        )
                    )
                    for other in matches
                )
            ]
            if len(matches) == 1:
                return matches[0]
            if previous_node is not None and matches:
                previous_rect = previous_node.rect
                previous_level = previous_node.get_attribute("aria-level")
                ranked = []
                for match in matches:
                    level = match.get_attribute("aria-level")
                    level_matches = (
                        not previous_level
                        or not level
                        or (
                            level.isdigit()
                            and previous_level.isdigit()
                            and int(level) == int(previous_level) + 1
                        )
                    )
                    distance = float(match.rect.get("y", 0)) - float(
                        previous_rect.get("y", 0)
                    )
                    if level_matches and distance >= 0:
                        ranked.append((distance, match))
                if ranked:
                    ranked.sort(key=lambda item: item[0])
                    if len(ranked) == 1 or ranked[0][0] < ranked[1][0]:
                        return ranked[0][1]
            return False

        try:
            result = WebDriverWait(self.driver, timeout_seconds).until(locate)
            if isinstance(result, WebElement):
                return result
            raise RuntimeError(f"树/级联节点返回无效元素：{label}")
        except TimeoutException as error:
            raise RuntimeError(f"没有唯一可见的树/级联节点：{label}") from error

    def _closest_tree_node(self, node: WebElement) -> WebElement:
        container = self.driver.execute_script(
            """
            return arguments[0].closest(
              'nz-tree-node,.ant-tree-treenode,.el-tree-node,tree-node,'
              + '.ant-cascader-menu-item,.el-cascader-node,li'
            ) || arguments[0];
            """,
            node,
        )
        return container if hasattr(container, "find_elements") else node

    def _expand_tree_node(self, node: WebElement) -> None:
        container = self._closest_tree_node(node)
        expanded = (
            container.get_attribute("aria-expanded")
            or node.get_attribute("aria-expanded")
            or ""
        ).lower()
        if expanded == "true":
            return
        switchers = container.find_elements(
            By.CSS_SELECTOR,
            "nz-tree-node-switcher,.ant-tree-switcher,"
            ".el-tree-node__expand-icon,.tree-node-expander,"
            ".ant-cascader-menu-item-expand-icon,.el-cascader-node__postfix,"
            "[aria-label*='expand'],[aria-label*='展开']",
        )
        target = next(
            (switcher for switcher in switchers if switcher.is_displayed()),
            node,
        )
        target.click()
        with suppress(TimeoutException):
            WebDriverWait(
                self.driver,
                self._settings.action_timeout_seconds,
            ).until(
                lambda _: (
                    container.get_attribute("aria-expanded")
                    or node.get_attribute("aria-expanded")
                    or ""
                ).lower()
                == "true"
            )

    def _select_picker_value(self, value: str, picker: str) -> None:
        date_part = value[:10] if len(value) >= 10 else ""
        time_part = value[11:19] if "T" in value else value if picker == "time" else ""
        if date_part:
            try:
                date_cell = self._find_date_cell(date_part)
                date_cell.click()
            except RuntimeError:
                self._select_wheel_date(date_part)
        if time_part:
            parts = time_part.split(":")
            columns = [
                column
                for column in self.driver.find_elements(
                    By.CSS_SELECTOR,
                    ".ant-picker-time-panel-column,.el-time-spinner__list,"
                    ".van-picker-column",
                )
                if column.is_displayed()
            ]
            for column, part in zip(columns, parts, strict=False):
                candidates = [
                    item
                    for item in column.find_elements(By.CSS_SELECTOR, "li,div")
                    if item.is_displayed()
                    and self._normalize_option_text(item.text) == part
                    and "disabled" not in (item.get_attribute("class") or "")
                ]
                if not candidates:
                    raise RuntimeError(f"时间选择器没有可用值：{part}")
                candidates[0].click()
        self._click_visible_button({"确定", "确认", "OK"}, required=False)

    def _find_date_cell(self, date_part: str) -> WebElement:
        desired_date = datetime.fromisoformat(date_part).date()
        direction = "next" if desired_date >= datetime.now().date() else "previous"
        for _ in range(25):
            match = self.driver.execute_script(_DATE_CELL_SCRIPT, date_part)
            if isinstance(match, WebElement):
                return match
            navigation_selector = (
                ".ant-picker-header-next-btn,.el-date-picker__next-btn,"
                ".flatpickr-next-month"
                if direction == "next"
                else ".ant-picker-header-prev-btn,.el-date-picker__prev-btn,"
                ".flatpickr-prev-month"
            )
            buttons = [
                button
                for button in self.driver.find_elements(
                    By.CSS_SELECTOR,
                    navigation_selector,
                )
                if button.is_displayed()
            ]
            if not buttons:
                break
            buttons[0].click()
        raise RuntimeError(f"日期选择器中没有可用日期：{date_part}")

    def _select_wheel_date(self, date_part: str) -> None:
        desired = datetime.fromisoformat(date_part).date()
        columns = [
            column
            for column in self.driver.find_elements(
                By.CSS_SELECTOR,
                ".van-picker-column,.el-date-picker .el-scrollbar",
            )
            if column.is_displayed()
        ]
        if len(columns) < 3:
            raise RuntimeError(f"日期选择器中没有可用日期：{date_part}")
        expected_parts = [desired.year, desired.month, desired.day]
        for column, expected_part in zip(columns[:3], expected_parts, strict=True):
            matches = []
            for item in column.find_elements(By.CSS_SELECTOR, "li,div"):
                numbers = re.findall(r"\d+", self._normalize_option_text(item.text))
                if (
                    item.is_displayed()
                    and numbers
                    and int(numbers[0]) == expected_part
                    and "disabled" not in (item.get_attribute("class") or "")
                ):
                    matches.append(item)
            if not matches:
                raise RuntimeError(f"滚轮日期选择器没有值：{expected_part}")
            matches[0].click()

    @staticmethod
    def _input_value_for_iso(
        input_element: WebElement,
        value: str,
        picker: str,
    ) -> str:
        input_type = (input_element.get_attribute("type") or "").lower()
        if picker == "date" or input_type == "date":
            return value[:10]
        if picker == "time" or input_type == "time":
            return value.split("T", maxsplit=1)[-1][:8]
        if input_type == "datetime-local":
            return value[:19]
        return value.replace("T", " ")[:19]

    @staticmethod
    def _display_matches_iso(display_value: str, iso_value: str) -> bool:
        expected_digits = "".join(re.findall(r"\d+", iso_value))[:14]
        actual_digits = "".join(re.findall(r"\d+", display_value))[:14]
        if len(expected_digits) >= 8:
            required_length = 14 if len(expected_digits) >= 14 else 8
            if (
                required_length == 14
                and len(actual_digits) == 12
                and expected_digits[12:14] == "00"
            ):
                required_length = 12
            return actual_digits[:required_length] == expected_digits[:required_length]
        return actual_digits == expected_digits

    def _find_present_element(self, target: ElementTarget) -> WebElement:
        resolved_target = self._target_with_snapshot_context(target)
        scope = enter_target_context(self.driver, resolved_target)
        search_scopes = self._search_scopes(scope, resolved_target)
        for by, value in self._locator_candidates(resolved_target):
            matches: list[WebElement] = []
            for search_scope in search_scopes:
                matches.extend(find_elements(self.driver, search_scope, by, value))
            matches = deduplicate(matches)
            if resolved_target.strict and len(matches) > 1:
                raise RuntimeError(
                    f"上传目标严格定位匹配到 {len(matches)} 个元素：{by}={value}"
                )
            if matches:
                return matches[0]
        raise RuntimeError(f"没有找到上传目标：{self._describe_target(target)}")

    def _upload_queue_contains(self, expected_names: set[str]) -> bool:
        queue_nodes = self.driver.find_elements(
            By.CSS_SELECTOR,
            ".ant-upload-list,.el-upload-list,.van-uploader__preview,"
            ".upload-list,.file-list,[role='list']",
        )
        visible_text = " ".join(
            node.text
            for node in queue_nodes
            if node.is_displayed()
        )
        titles = {
            element.get_attribute("title") or ""
            for node in queue_nodes
            for element in node.find_elements(By.CSS_SELECTOR, "[title]")
        }
        return all(
            name in visible_text or name in titles for name in expected_names
        )

    def _upload_in_progress(self) -> bool:
        return any(
            element.is_displayed()
            for element in self.driver.find_elements(
                By.CSS_SELECTOR,
                ".ant-upload-list-item-uploading,.el-upload-list__item.is-uploading,"
                ".van-uploader__upload,.uploading,[aria-busy='true']",
            )
        )

    def _click_visible_button(
        self,
        labels: set[str],
        *,
        required: bool = True,
    ) -> bool:
        matches = []
        for candidate in self.driver.find_elements(
            By.CSS_SELECTOR,
            "button,[role='button'],a",
        ):
            label = self._normalize_option_text(
                candidate.text
                or candidate.get_attribute("aria-label")
                or candidate.get_attribute("title")
                or ""
            )
            if candidate.is_displayed() and label in labels:
                matches.append(candidate)
        if not matches:
            if required:
                raise RuntimeError(f"没有找到可见按钮：{sorted(labels)}")
            return False
        matches[-1].click()
        return True

    def _resolve_rich_text_editor(self, host: WebElement) -> WebElement:
        tag_name = host.tag_name.lower()
        if tag_name == "iframe":
            self.driver.switch_to.frame(host)
            return self.driver.find_element(
                By.CSS_SELECTOR,
                "body#tinymce[contenteditable='true'],body[contenteditable='true']",
            )
        if (host.get_attribute("contenteditable") or "").lower() == "true":
            return host

        scopes: list[SearchContext] = [host]
        with suppress(WebDriverException):
            scopes.insert(0, host.shadow_root)
        for scope in scopes:
            frames = scope.find_elements(
                By.CSS_SELECTOR,
                "iframe.tox-edit-area__iframe,iframe[id$='_ifr'],iframe",
            )
            if frames:
                self.driver.switch_to.frame(frames[0])
                return self.driver.find_element(
                    By.CSS_SELECTOR,
                    "body#tinymce[contenteditable='true'],"
                    "body[contenteditable='true']",
                )
            editors = scope.find_elements(
                By.CSS_SELECTOR,
                "[contenteditable='true'],textarea",
            )
            if editors:
                return editors[0]
        raise RuntimeError("目标中没有可编辑的富文本正文")

    def assert_condition(
        self,
        condition: str,
        expected_value: str,
        target: ElementTarget | None,
        attribute: str | None,
        row_text: str | None,
        row_key: str | None,
        row_key_attribute: str,
        column: str | None,
        timeout_seconds: float,
        stable_for_ms: int,
    ) -> dict[str, Any]:
        def evaluate(_: WebDriver | None = None) -> bool:
            try:
                return self._evaluate_assertion(
                    condition,
                    expected_value,
                    target,
                    attribute,
                    row_text,
                    row_key,
                    row_key_attribute,
                    column,
                )
            except (TimeoutException, WebDriverException, RuntimeError):
                return False

        try:
            WebDriverWait(self.driver, timeout_seconds).until(evaluate)
            required_stability = max(
                stable_for_ms,
                300 if condition.endswith(("not_visible", "absent")) else 0,
            )
            if required_stability:
                time.sleep(required_stability / 1000)
                if not evaluate():
                    raise AssertionError("断言在稳定窗口内发生反转")
        except (TimeoutException, AssertionError) as error:
            raise AssertionError(
                f"断言失败：{condition} -> {expected_value!r}"
            ) from error
        return {
            "condition": condition,
            "expected": expected_value,
            "attribute": attribute,
            "stable_for_ms": stable_for_ms,
        }

    def _evaluate_assertion(
        self,
        condition: str,
        expected_value: str,
        target: ElementTarget | None,
        attribute: str | None,
        row_text: str | None,
        row_key: str | None,
        row_key_attribute: str,
        column: str | None,
    ) -> bool:
        if condition == "text_visible":
            if target is not None:
                return expected_value in self._normalize_option_text(
                    self._find_element(target).text
                )
            reset_context(self.driver)
            return expected_value in self.driver.find_element(By.TAG_NAME, "body").text
        elif condition == "text_any_visible":
            expected_options = self._parse_expected_order(expected_value)
            if not expected_options:
                raise ValueError("text_any_visible 至少需要一个候选文本")
            visible_text = self._visible_text_corpus(target)
            return any(option in visible_text for option in expected_options)
        elif condition == "text_not_visible":
            if target is not None:
                try:
                    return expected_value not in self._normalize_option_text(
                        self._find_element(target).text
                    )
                except (TimeoutException, RuntimeError):
                    return True
            reset_context(self.driver)
            return expected_value not in self.driver.find_element(By.TAG_NAME, "body").text
        elif condition == "url_contains":
            return expected_value in self.driver.current_url
        elif condition == "title_contains":
            return expected_value in self.driver.title
        elif condition == "element_visible":
            if target is None:
                raise ValueError("element_visible 断言缺少 target")
            return self._is_target_visible(target)
        elif condition == "element_not_visible":
            if target is None:
                raise ValueError("element_not_visible 断言缺少 target")
            return not self._is_target_visible(target)
        elif condition in {
            "value_equals",
            "checked",
            "not_checked",
            "selected",
            "not_selected",
            "enabled",
            "disabled",
            "attribute_equals",
            "editor_content_equals",
        }:
            if target is None:
                raise ValueError(f"{condition} 断言缺少 target")
            element = self._find_element(target)
            if condition == "value_equals":
                return self._read_editable_value(element) == expected_value
            if condition == "checked":
                return self._element_checked(
                    self._resolve_checkable_control(element)
                )
            if condition == "not_checked":
                return not self._element_checked(
                    self._resolve_checkable_control(element)
                )
            if condition == "selected":
                selected_value = self._read_select_value(element)
                return (
                    self._selection_contains(selected_value, expected_value)
                    if expected_value
                    else self._is_option_selected(element)
                )
            if condition == "not_selected":
                selected_value = self._read_select_value(element)
                return (
                    not self._selection_contains(selected_value, expected_value)
                    if expected_value
                    else not self._is_option_selected(element)
                )
            if condition == "enabled":
                return element.is_enabled()
            if condition == "disabled":
                return not element.is_enabled() or (
                    element.get_attribute("aria-disabled") or ""
                ).lower() == "true"
            if condition == "attribute_equals":
                if attribute is None:
                    raise ValueError("attribute_equals 缺少 attribute")
                return (element.get_attribute(attribute) or "") == expected_value
            element = self._resolve_rich_text_editor(element)
            content = (
                element.get_attribute("innerHTML")
                or element.get_attribute("value")
                or element.text
            )
            return expected_value in (content or "")
        elif condition == "count_equals":
            if target is None:
                raise ValueError("count_equals 断言缺少 target")
            return self._target_count(target) == int(expected_value)
        elif condition == "order_equals":
            if target is None:
                raise ValueError("order_equals 断言缺少 target")
            expected_order = self._parse_expected_order(expected_value)
            actual_order = [
                self._normalize_option_text(
                    element.text
                    or element.get_attribute("aria-label")
                    or element.get_attribute("title")
                    or element.get_attribute("value")
                    or ""
                )
                for element in self._target_elements(target)
            ]
            return actual_order == expected_order
        elif condition in {"layer_present", "layer_absent"}:
            reset_context(self.driver)
            layers = [
                element
                for element in self.driver.find_elements(
                    By.CSS_SELECTOR,
                    "[role='dialog'],.ant-drawer-open,[role='listbox'],"
                    "[role='menu'],.ant-select-dropdown:not("
                    ".ant-select-dropdown-hidden),.el-popper,.van-popup",
                )
                if element.is_displayed()
                and (
                    not expected_value
                    or expected_value
                    in self._normalize_option_text(element.text)
                )
            ]
            return bool(layers) if condition == "layer_present" else not layers
        elif condition in {"frame_present", "frame_absent"}:
            if target is None:
                raise ValueError(f"{condition} 断言缺少 target")
            try:
                present = self._is_target_visible(target)
            except (TimeoutException, RuntimeError, WebDriverException):
                present = False
            return present if condition == "frame_present" else not present
        elif condition == "upload_complete":
            if target is None:
                raise ValueError("upload_complete 断言缺少 target")
            root = self._find_element(target)
            expected_names = {
                normalized
                for raw_item in re.split(r"[,|]", expected_value)
                if (normalized := raw_item.strip())
            }
            root_text = root.text
            return (
                not self._upload_in_progress()
                and all(name in root_text for name in expected_names)
            )
        elif condition == "table_cell_equals":
            if target is None or column is None:
                raise ValueError("table_cell_equals 断言参数不完整")
            try:
                self.grid_cell(
                    target,
                    row_text,
                    row_key,
                    row_key_attribute,
                    column,
                    "assert",
                    expected_value,
                    0,
                )
            except (AssertionError, RuntimeError):
                return False
            return True
        raise ValueError(f"不支持的断言条件：{condition}")

    @staticmethod
    def _parse_expected_order(expected_value: str) -> list[str]:
        with suppress(json.JSONDecodeError):
            parsed = json.loads(expected_value)
            if isinstance(parsed, list) and all(
                isinstance(item, str) for item in parsed
            ):
                return [
                    SeleniumBrowser._normalize_option_text(item)
                    for item in parsed
                ]
        return [
            SeleniumBrowser._normalize_option_text(item)
            for item in expected_value.split("|")
            if SeleniumBrowser._normalize_option_text(item)
        ]

    def _visible_text_corpus(self, target: ElementTarget | None) -> str:
        if target is not None:
            elements = [self._find_element(target)]
            fragments: list[str] = []
        else:
            reset_context(self.driver)
            fragments = [self.driver.find_element(By.TAG_NAME, "body").text]
            elements = [
                element
                for element in self.driver.find_elements(
                    By.CSS_SELECTOR,
                    "input,textarea,select,[role='combobox'],"
                    ".ant-select-selection-item,.el-select__selected-item",
                )
                if element.is_displayed()
            ]
        for element in elements:
            fragments.extend(
                [
                    element.text,
                    element.get_attribute("value") or "",
                    element.get_attribute("title") or "",
                    element.get_attribute("aria-label") or "",
                ]
            )
            if element.tag_name.lower() == "select":
                fragments.extend(
                    option.text
                    for option in element.find_elements(
                        By.CSS_SELECTOR,
                        "option:checked",
                    )
                )
        return self._normalize_option_text(" ".join(fragments))

    def _target_elements(self, target: ElementTarget) -> list[WebElement]:
        resolved_target = self._target_with_snapshot_context(target)
        scope = enter_target_context(self.driver, resolved_target)
        search_scopes = self._search_scopes(scope, resolved_target)
        for by, value in self._locator_candidates(resolved_target):
            matches = deduplicate(
                [
                    element
                    for search_scope in search_scopes
                    for element in find_elements(
                        self.driver,
                        search_scope,
                        by,
                        value,
                    )
                    if element.is_displayed()
                ]
            )
            if matches:
                return matches
        return []

    def _target_count(self, target: ElementTarget) -> int:
        resolved_target = self._target_with_snapshot_context(target)
        scope = enter_target_context(self.driver, resolved_target)
        search_scopes = self._search_scopes(scope, resolved_target)
        matches: list[WebElement] = []
        for by, value in self._locator_candidates(resolved_target):
            for search_scope in search_scopes:
                matches.extend(
                    element
                    for element in find_elements(
                        self.driver,
                        search_scope,
                        by,
                        value,
                    )
                    if element.is_displayed()
                )
            if matches:
                break
        return len(deduplicate(matches))

    def _find_element(self, target: ElementTarget) -> WebElement:
        resolved_target = self._target_with_snapshot_context(target)
        scope = enter_target_context(self.driver, resolved_target)
        search_scopes = self._search_scopes(scope, resolved_target)
        candidates = self._locator_candidates(resolved_target)
        errors: list[str] = []

        def locate(_: WebDriver) -> WebElement | bool:
            for by, value in candidates:
                matches: list[WebElement] = []
                for search_scope in search_scopes:
                    try:
                        matches.extend(
                            element
                            for element in find_elements(
                                self.driver,
                                search_scope,
                                by,
                                value,
                            )
                            if element.is_displayed()
                        )
                    except WebDriverException as error:
                        errors.append(f"{by}={value}: {error.msg}")
                matches = deduplicate(matches)
                if not matches:
                    continue
                if resolved_target.strict and len(matches) != 1:
                    errors.append(
                        f"{by}={value}: 严格定位匹配到 {len(matches)} 个可见元素"
                    )
                    continue
                return matches[0]
            return False

        try:
            result = WebDriverWait(
                self.driver,
                self._settings.action_timeout_seconds,
            ).until(locate)
            if isinstance(result, WebElement):
                return result
            raise TimeoutException("定位结果不是 WebElement")
        except TimeoutException:
            pass

        if resolved_target.coordinates is not None and not candidates:
            element = self.driver.execute_script(
                "return document.elementFromPoint(arguments[0], arguments[1]);",
                resolved_target.coordinates.x,
                resolved_target.coordinates.y,
            )
            if isinstance(element, WebElement) and element.is_displayed():
                return element
        raise TimeoutException("; ".join(errors) or "没有可用的 DOM 定位器")

    def _is_target_visible(self, target: ElementTarget) -> bool:
        resolved_target = self._target_with_snapshot_context(target)
        scope = enter_target_context(self.driver, resolved_target)
        search_scopes = self._search_scopes(scope, resolved_target)
        matched = False
        for by, value in self._locator_candidates(resolved_target):
            for search_scope in search_scopes:
                try:
                    elements = find_elements(
                        self.driver,
                        search_scope,
                        by,
                        value,
                    )
                    matched = matched or any(
                        element.is_displayed() for element in elements
                    )
                except WebDriverException:
                    continue
        if matched:
            return True
        if resolved_target.coordinates is not None:
            return bool(
                self.driver.execute_script(
                    "return Boolean(document.elementFromPoint(arguments[0], arguments[1]));",
                    resolved_target.coordinates.x,
                    resolved_target.coordinates.y,
                )
            )
        return False

    def _target_with_snapshot_context(self, target: ElementTarget) -> ElementTarget:
        if target.context or target.mark_id is None:
            return target
        context = self._mark_contexts.get(target.mark_id)
        return (
            target.model_copy(update={"context": context}, deep=True)
            if context
            else target
        )

    def _search_scopes(
        self,
        scope: SearchContext,
        target: ElementTarget,
    ) -> list[SearchContext]:
        base_scopes: list[SearchContext] = [scope]
        if target.layer != "any" and scope is self.driver:
            try:
                modal_layer = find_active_layer(
                    self.driver,
                    include_popups=False,
                )
                top_layer = find_active_layer(
                    self.driver,
                    include_popups=True,
                )
            except WebDriverException:
                modal_layer = None
                top_layer = None
            if target.layer == "top":
                if top_layer is None:
                    raise RuntimeError("目标要求最上层弹层，但当前没有可见弹层")
                base_scopes = [top_layer]
            else:
                layers = [
                    layer
                    for layer in (top_layer, modal_layer)
                    if layer is not None
                ]
                base_scopes = list(deduplicate(layers)) or base_scopes
        if not target.within_css:
            return base_scopes
        roots: list[SearchContext] = [
            element
            for base_scope in base_scopes
            for element in find_elements(
                self.driver,
                base_scope,
                By.CSS_SELECTOR,
                target.within_css,
            )
            if element.is_displayed()
        ]
        if target.strict and len(roots) != 1:
            raise RuntimeError(
                f"within_css 必须唯一：{target.within_css}，实际 {len(roots)} 个"
            )
        return roots

    @staticmethod
    def _locator_candidates(target: ElementTarget) -> list[tuple[str, str]]:
        candidates: list[tuple[str, str]] = []
        if target.mark_id is not None:
            candidates.append(
                (By.CSS_SELECTOR, f'[data-test-agent-id="{target.mark_id}"]')
            )
        if target.css:
            xpath = SeleniumBrowser._playwright_has_text_xpath(target.css)
            candidates.append(
                (By.XPATH, xpath) if xpath is not None else (By.CSS_SELECTOR, target.css)
            )
        if target.test_id:
            candidates.append(
                (
                    By.CSS_SELECTOR,
                    f'[data-testid="{SeleniumBrowser._css_string(target.test_id)}"]',
                )
            )
        for attribute, value in (
            ("name", target.name),
            ("aria-label", target.aria_label),
            ("placeholder", target.placeholder),
            ("title", target.title),
            ("role", target.role),
        ):
            if value:
                candidates.append(
                    (
                        By.XPATH,
                        f"//*[@{attribute}={SeleniumBrowser._xpath_literal(value)}]",
                    )
                )
        if target.label:
            literal = SeleniumBrowser._xpath_literal(target.label)
            candidates.append(
                (
                    By.XPATH,
                    "//*[self::label or contains(@class,'form-label') or "
                    f"contains(@class,'form-item-label')][contains(normalize-space(.), {literal})]"
                    "/ancestor::*[contains(@class,'form-item') or self::nz-form-item or "
                    "self::tc-form-item][1]//*[self::input or self::textarea or self::select "
                    "or @role='combobox' or @role='switch'][1]",
                )
            )
        if target.text:
            literal = SeleniumBrowser._xpath_literal(target.text)
            candidates.append(
                (
                    By.XPATH,
                    "//*[self::button or self::a or self::label or self::li "
                    "or @role='button' or @role='link' or @role='option' "
                    "or @role='treeitem' or @role='gridcell' or @role='row']"
                    f"[contains(normalize-space(.), {literal})]",
                )
            )
        return candidates

    @staticmethod
    def _css_string(value: str) -> str:
        return value.replace("\\", "\\\\").replace('"', '\\"')

    @staticmethod
    def _playwright_has_text_xpath(selector: str) -> str | None:
        match = _HAS_TEXT_SELECTOR_PATTERN.fullmatch(selector.strip())
        if match is None:
            return None

        tag = match.group("tag") or "*"
        text = match.group("text")
        predicates = [
            f"contains(normalize-space(.), {SeleniumBrowser._xpath_literal(text)})"
        ]
        classes = [
            class_name
            for class_name in match.group("classes").split(".")
            if class_name
        ]
        predicates.extend(
            "contains(concat(' ', normalize-space(@class), ' '), "
            f"{SeleniumBrowser._xpath_literal(f' {class_name} ')})"
            for class_name in classes
        )
        return f"//{tag}[{' and '.join(predicates)}]"

    @staticmethod
    def _is_safe_javascript_click_target(element: WebElement) -> bool:
        try:
            tag_name = element.tag_name.lower()
            role = (element.get_attribute("role") or "").lower()
            input_type = (element.get_attribute("type") or "").lower()
        except WebDriverException:
            return False
        if tag_name == "label":
            find_elements = getattr(element, "find_elements", None)
            if not callable(find_elements):
                return False
            with suppress(WebDriverException):
                return bool(
                    find_elements(
                        By.CSS_SELECTOR,
                        'input[type="radio"],input[type="checkbox"]',
                    )
                )
            return False
        return (
            role in {"radio", "checkbox"}
            or (tag_name == "input" and input_type in {"radio", "checkbox"})
        )

    @staticmethod
    def _xpath_literal(value: str) -> str:
        if "'" not in value:
            return f"'{value}'"
        if '"' not in value:
            return f'"{value}"'
        parts = value.split("'")
        return "concat(" + ", \"'\", ".join(f"'{part}'" for part in parts) + ")"

    @staticmethod
    def _describe_target(target: ElementTarget) -> str:
        return target.model_dump_json(exclude_none=True)
