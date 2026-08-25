"""Topmost overlay discovery independent of component framework."""

from __future__ import annotations

from selenium.webdriver.remote.webdriver import WebDriver
from selenium.webdriver.remote.webelement import WebElement

ACTIVE_LAYER_SCRIPT = r"""
const includePopups = Boolean(arguments[0]);
const selector = includePopups
  ? [
      '[role="dialog"]', '.ant-modal-wrap', '.ant-drawer-open',
      '[role="listbox"]', '[role="menu"]',
      '.ant-select-dropdown:not(.ant-select-dropdown-hidden)',
      '.el-popper:not([style*="display: none"])', '.van-popup'
    ].join(',')
  : [
      '[role="dialog"]', '.ant-modal-wrap', '.ant-drawer-open',
      '.el-dialog__wrapper:not([style*="display: none"])',
      '.van-dialog', '.van-action-sheet'
    ].join(',');
const candidates = [...document.querySelectorAll(selector)].filter(element => {
  const rect = element.getBoundingClientRect();
  const style = window.getComputedStyle(element);
  return rect.width > 0 && rect.height > 0
    && style.display !== 'none' && style.visibility !== 'hidden'
    && Number(style.opacity || 1) > 0;
});
candidates.sort((left, right) => {
  const leftZ = Number.parseInt(window.getComputedStyle(left).zIndex || '0', 10) || 0;
  const rightZ = Number.parseInt(window.getComputedStyle(right).zIndex || '0', 10) || 0;
  if (leftZ !== rightZ) return rightZ - leftZ;
  return left.compareDocumentPosition(right) & Node.DOCUMENT_POSITION_FOLLOWING ? 1 : -1;
});
return candidates[0] || null;
"""


def active_layer(driver: WebDriver, *, include_popups: bool) -> WebElement | None:
    candidate = driver.execute_script(ACTIVE_LAYER_SCRIPT, include_popups)
    return candidate if isinstance(candidate, WebElement) else None
