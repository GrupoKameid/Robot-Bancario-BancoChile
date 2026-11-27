                                                                 

                                                                           
                                                                           
                                                                           
             

       
                                                                           
                                                                    
                                                                          
                                                                    
                                                                           
                                          
   

from __future__ import annotations

import glob
import hashlib
import json
import os
import re
import shutil
import time
import uuid
import unicodedata
from datetime import date, datetime, timedelta
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse
from typing import Any, List, Optional, Sequence

from selenium.common.exceptions import StaleElementReferenceException, WebDriverException
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.remote.webdriver import WebDriver
from selenium.webdriver.remote.webelement import WebElement

from .config import Config
from .logger import Logger
from .business_calendar import is_chile_business_day, previous_chile_business_day

DEFAULT_LOGIN_URL = (
    "https://login.portalempresas.bancochile.cl/bancochile-web/empresa/login/index.html#/login"
)

DEFAULT_RUT_SELECTORS = [
    "input#iduserName",
    'input[formcontrolname="rut" i]',
    'input[name*="rut" i]',
    'input[id*="rut" i]',
    'input[placeholder*="rut" i]',
    'input[aria-label*="rut" i]',
    'input[autocomplete="username"]',
]
DEFAULT_PASSWORD_SELECTORS = [
    "input#ppriv_emp-login-click-input-password",
    'input[type="password"]',
    'input[formcontrolname*="pass" i]',
    'input[formcontrolname*="clave" i]',
    'input[name*="pass" i]',
    'input[name*="clave" i]',
    'input[id*="pass" i]',
    'input[id*="clave" i]',
    'input[autocomplete="current-password"]',
]
DEFAULT_SUBMIT_SELECTORS = ["button#idIngresar"]
DEFAULT_SUBMIT_TEXTS = ["Ingresar"]

DEFAULT_SALDOS_TEXTS = ["ir a saldos y movimientos", "saldos y movimientos"]
DEFAULT_SALDOS_SELECTORS = [
    'a[href*="saldos" i][href*="movimientos" i]',
    '[data-testid*="saldos" i][data-testid*="movimientos" i]',
    '[id*="saldos" i][id*="movimientos" i]',
    '[aria-label*="saldos y movimientos" i]',
]

DEFAULT_COMPANY_RUTS = [
    "76.031.188-k",
    "76.031.191-k",
    "76.079.109-1",
    "76.115.651-9",
    "76.169.935-0",
    "76.169.983-0",
]

COMPANY_NAME_BY_RUT = {
    "76031188K": "Kameid",
    "76031191K": "AKR",
    "760791091": "Cerro Grande",
    "761156519": "Vastus",
    "761699350": "Onix",
    "768271216": "Príncipe de Vergara",
    "769637729": "Millasur",
}

EXCLUDED_COMPANY_RUTS = frozenset({
    "768271216",
    "769637729",
})
DEFAULT_COMPANY_SELECTOR_SELECTORS = [
    "button#input-selector",
    'button[aria-haspopup="true"][aria-label*="empresa seleccionada" i]',
    'button.selector-empresas__btn',
    '[class*="selector-empresas"] button',
]
DEFAULT_COMPANY_SEARCH_SELECTORS = [
    'input[placeholder*="rut" i]',
    'input[aria-label*="rut" i]',
    'input[name*="rut" i]',
    'input[id*="rut" i]',
    'input[placeholder*="buscar" i]',
    'input[aria-label*="buscar" i]',
    'input[placeholder*="empresa" i]',
    'input[aria-label*="empresa" i]',
    'input[type="search"]',
]

_FIND_COMPANY_SELECTOR_JS = r"""
// Fallback deliberadamente estricto: JAMÁS considerar enlaces genéricos
// (por ejemplo, "Centro de Ayuda") como selector de empresas.
const roots = [];
(function collect(root) {
  roots.push(root);
  root.querySelectorAll('*').forEach(el => { if (el.shadowRoot) collect(el.shadowRoot); });
})(document);
function visible(el) {
  const r = el.getBoundingClientRect();
  if (r.width <= 0 || r.height <= 0) return false;
  const cs = getComputedStyle(el);
  return cs.visibility !== 'hidden' && cs.display !== 'none';
}
const selectors = [
  'button#input-selector',
  'button.selector-empresas__btn',
  'button[class*="selector-empresas"]',
  'button[aria-label*="empresa seleccionada" i]',
  'button[aria-haspopup="true"][aria-label*="empresa" i]',
  '[role="button"][aria-label*="empresa seleccionada" i]'
].join(',');
for (const root of roots) {
  for (const el of root.querySelectorAll(selectors)) {
    if (!visible(el) || el.disabled) continue;
    const tag = (el.tagName || '').toLowerCase();
    const role = (el.getAttribute('role') || '').toLowerCase();
    if (tag !== 'button' && role !== 'button') continue;
    return el;
  }
}
return null;
"""

_FIND_COMPANY_SEARCH_INPUT_JS = r"""
const roots = [];
(function collect(root) {
  roots.push(root);
  root.querySelectorAll('*').forEach(el => { if (el.shadowRoot) collect(el.shadowRoot); });
})(document);
function visible(el) {
  const r = el.getBoundingClientRect();
  if (r.width <= 0 || r.height <= 0) return false;
  const cs = getComputedStyle(el);
  return cs.visibility !== 'hidden' && cs.display !== 'none';
}
let best = null, bestScore = -Infinity;
for (const root of roots) {
  for (const el of root.querySelectorAll('input')) {
    if (!visible(el) || ['hidden','password','checkbox','radio'].includes((el.type || '').toLowerCase())) continue;
    const attrs = [
      el.getAttribute('placeholder') || '', el.getAttribute('aria-label') || '',
      el.getAttribute('name') || '', el.getAttribute('id') || '',
      el.getAttribute('formcontrolname') || '',
      String(el.className && el.className.baseVal !== undefined ? el.className.baseVal : (el.className || ''))
    ].join(' ').toLowerCase();
    let parentMeta = '';
    const p = el.closest('[role="dialog"],[role="listbox"],[class*="selector"],[class*="empresa"],[class*="dropdown"],mat-menu');
    if (p) parentMeta = ((p.getAttribute('class') || '') + ' ' + (p.getAttribute('role') || '')).toLowerCase();
    let score = 0;
    if (attrs.includes('rut')) score += 180;
    if (attrs.includes('empresa')) score += 140;
    if (attrs.includes('buscar') || attrs.includes('search')) score += 120;
    if (/empresa|selector|dropdown|listbox/.test(parentMeta)) score += 80;
    if ((el.placeholder || '').length > 0) score += 10;
    if (score > bestScore) { best = el; bestScore = score; }
  }
}
return best;
"""

_FIND_COMPANY_OPTION_JS = r"""
const wanted = (arguments[0] || '').toString().toUpperCase().replace(/[^0-9K]/g, '');
if (!wanted) return null;
const roots = [];
(function collect(root) {
  roots.push(root);
  root.querySelectorAll('*').forEach(el => { if (el.shadowRoot) collect(el.shadowRoot); });
})(document);
function visible(el) {
  const r = el.getBoundingClientRect();
  if (r.width <= 0 || r.height <= 0) return false;
  const cs = getComputedStyle(el);
  return cs.visibility !== 'hidden' && cs.display !== 'none';
}
function clickableAncestor(el) {
  let node = el;
  while (node && node !== document.body) {
    const tag = (node.tagName || '').toLowerCase();
    const role = (node.getAttribute('role') || '').toLowerCase();
    if ((tag === 'button' || tag === 'a' || role === 'option' || role === 'menuitem' || role === 'button' || node.hasAttribute?.('tabindex')) && visible(node) && !node.disabled) {
      return node;
    }
    node = node.parentElement;
  }
  return el;
}
let best = null, bestScore = -Infinity;
for (const root of roots) {
  for (const el of root.querySelectorAll('button,a,li,mat-option,mat-list-option,[role="option"],[role="menuitem"],[role="listitem"],[role="button"],div,span,p')) {
    if (!visible(el)) continue;
    const rawMeta = [
      el.textContent || '', el.getAttribute('aria-label') || '', el.getAttribute('title') || '',
      el.getAttribute('value') || '', el.getAttribute('data-rut') || '',
      el.getAttribute('data-testid') || '', el.getAttribute('id') || ''
    ].join(' ');
    const text = (el.textContent || '').replace(/\s+/g, ' ').trim();
    if (!rawMeta.trim() || rawMeta.length > 400) continue;
    const compact = rawMeta.toUpperCase().replace(/[^0-9K]/g, '');
    if (!compact.includes(wanted)) continue;
    if (Array.from(el.children).some(ch => (ch.textContent || '').toUpperCase().replace(/[^0-9K]/g, '').includes(wanted))) continue;
    const role = (el.getAttribute('role') || '').toLowerCase();
    const cls = String(el.className && el.className.baseVal !== undefined ? el.className.baseVal : (el.className || '')).toLowerCase();
    let score = 1000 - Math.min(text.length, 260);
    if (compact === wanted) score += 300;
    if (role === 'option' || role === 'menuitem') score += 220;
    if (/(empresa|selector|dropdown|listbox)/.test(cls)) score += 80;
    const target = clickableAncestor(el);
    if (target !== el) score += 40;
    if (score > bestScore) { best = target; bestScore = score; }
  }
}
return best;
"""

DEFAULT_DATE_TRIGGER_SELECTORS = [
    'mat-datepicker-toggle button',
    'button[aria-label*="calendario" i]',
    'button[aria-label*="calendar" i]',
    '[class*="datepicker-toggle"] button',
    '[class*="date-picker"] button',
]
DEFAULT_START_DATE_SELECTORS = [
    'input[matStartDate]',
    'input[matstartdate]',
    'input[formcontrolname*="start" i]',
    'input[formcontrolname*="inicio" i]',
    'input[formcontrolname*="desde" i]',
    'input[aria-label*="fecha de inicio" i]',
    'input[aria-label*="fecha desde" i]',
    'input[aria-label*="start date" i]',
]
DEFAULT_END_DATE_SELECTORS = [
    'input[matEndDate]',
    'input[matenddate]',
    'input[formcontrolname*="end" i]',
    'input[formcontrolname*="fin" i]',
    'input[formcontrolname*="hasta" i]',
    'input[aria-label*="fecha de fin" i]',
    'input[aria-label*="fecha hasta" i]',
    'input[aria-label*="end date" i]',
]
DEFAULT_DOWNLOAD_SELECTORS = [
    'i.mrv-ico-download-bottom',
    'i[class~="mrv-ico-download-bottom"]',
    'button[aria-label*="descargar" i]',
    '[role="button"][aria-label*="descargar" i]',
    'button[title*="descargar" i]',
    '[role="button"][title*="descargar" i]',
    'button[aria-label*="download" i]',
    '[role="button"][aria-label*="download" i]',
]

_FIND_DATE_RANGE_TRIGGER_JS = r"""
const norm = s => (s || '').replace(/\s+/g, ' ').trim()
  .normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
const roots = [];
(function collect(root) {
  roots.push(root);
  root.querySelectorAll('*').forEach(el => { if (el.shadowRoot) collect(el.shadowRoot); });
})(document);
function visible(el) {
  const r = el.getBoundingClientRect();
  if (r.width <= 0 || r.height <= 0) return false;
  const cs = getComputedStyle(el);
  return cs.visibility !== 'hidden' && cs.display !== 'none';
}
const datePair = /\b\d{2}\/\d{2}\/\d{4}\s*[–-]\s*\d{2}\/\d{2}\/\d{4}\b/;
let best = null;
let bestScore = -Infinity;
for (const root of roots) {
  for (const el of root.querySelectorAll('*')) {
    if (!visible(el)) continue;
    const t = norm(el.textContent);
    const a = norm(el.getAttribute('aria-label') || '');
    const title = norm(el.getAttribute('title') || '');
    const cls = norm(String(el.className && el.className.baseVal !== undefined ? el.className.baseVal : (el.className || '')));
    const meta = `${a} ${title} ${cls}`;
    let score = 0;
    if (datePair.test(t)) score += 100;
    if (meta.includes('datepicker') || meta.includes('date picker') || meta.includes('calendar') || meta.includes('calendario')) score += 80;
    if (/^(BUTTON|INPUT)$/.test(el.tagName)) score += 30;
    if (el.closest('mat-form-field, mat-date-range-input, [class*="date"]')) score += 20;
    if (score > bestScore) {
      best = el;
      bestScore = score;
    }
  }
}
if (!best || bestScore < 100) return null;
const clickable = best.closest('button,[role="button"],input,[tabindex]');
return clickable || best;
"""

_FIND_DATE_INPUTS_JS = r"""
const roots = [];
(function collect(root) {
  roots.push(root);
  root.querySelectorAll('*').forEach(el => { if (el.shadowRoot) collect(el.shadowRoot); });
})(document);
function visible(el) {
  const r = el.getBoundingClientRect();
  if (r.width <= 0 || r.height <= 0) return false;
  const cs = getComputedStyle(el);
  return cs.visibility !== 'hidden' && cs.display !== 'none';
}
const inputs = [];
for (const root of roots) {
  for (const el of root.querySelectorAll('input')) {
    if (!visible(el) || el.type === 'hidden') continue;
    const attrs = [
      el.getAttribute('matStartDate') || '', el.getAttribute('matEndDate') || '',
      el.getAttribute('aria-label') || '', el.getAttribute('placeholder') || '',
      el.getAttribute('name') || '', el.getAttribute('id') || '',
      el.getAttribute('formcontrolname') || '',
      String(el.className && el.className.baseVal !== undefined ? el.className.baseVal : (el.className || ''))
    ].join(' ').toLowerCase();
    const value = el.value || '';
    const dateish = /\d{1,2}\/\d{1,2}\/\d{2,4}/.test(value) || /fecha|date|desde|hasta|inicio|fin|start|end/.test(attrs);
    if (dateish) inputs.push({el, attrs, value});
  }
}
function score(item, kind) {
  const a = item.attrs;
  let s = 0;
  if (kind === 'start') {
    if (a.includes('matstartdate')) s += 200;
    if (a.includes('fecha desde')) s += 120;
    if (a.includes('desde')) s += 100;
    if (a.includes('inicio')) s += 90;
    if (a.includes('start')) s += 80;
  } else {
    if (a.includes('matenddate')) s += 200;
    if (a.includes('fecha hasta')) s += 120;
    if (a.includes('hasta')) s += 100;
    if (a.includes('fin')) s += 90;
    if (a.includes('end')) s += 80;
  }
  if (/dd\/mm\/yyyy|dd\/mm\/aaaa/.test(a)) s += 10;
  return s;
}
let start = null, end = null;
let startScore = -1, endScore = -1;
for (const item of inputs) {
  const ss = score(item, 'start');
  const es = score(item, 'end');
  if (ss > startScore) { start = item.el; startScore = ss; }
  if (es > endScore) { end = item.el; endScore = es; }
}
if (start === end) {
  const ordered = inputs.map(x => x.el);
  if (ordered.length >= 2) { start = ordered[0]; end = ordered[1]; }
}
return [start || null, end || null];
"""

_FIND_DOWNLOAD_BUTTON_JS = r"""
const norm = s => (s || '').replace(/\s+/g, ' ').trim().toLowerCase();
const roots = [];
(function collect(root) {
  roots.push(root);
  root.querySelectorAll('*').forEach(el => { if (el.shadowRoot) collect(el.shadowRoot); });
})(document);
function visible(el) {
  const r = el.getBoundingClientRect();
  if (r.width <= 0 || r.height <= 0) return false;
  const cs = getComputedStyle(el);
  return cs.visibility !== 'hidden' && cs.display !== 'none';
}
function clickableAncestor(el) {
  let node = el;
  while (node && node !== document.body) {
    const tag = (node.tagName || '').toLowerCase();
    const role = norm(node.getAttribute && node.getAttribute('role') || '');
    if ((tag === 'button' || tag === 'a' || role === 'button' || node.hasAttribute?.('tabindex')) && visible(node) && !node.disabled) {
      return node;
    }
    node = node.parentElement;
  }
  return el;
}

// Evidencia concreta proporcionada por inspección del DOM del portal: \n// <i aria-hidden="true" class="mrv-ico-download-bottom mr-0 text--big ng-star-inserted">
// Se prioriza este icono sobre cualquier otro candidato.
for (const root of roots) {
  const icons = root.querySelectorAll('i.mrv-ico-download-bottom, i[class~="mrv-ico-download-bottom"]');
  for (const icon of icons) {
    if (visible(icon)) return clickableAncestor(icon);
  }
}

const candidates = [];
for (const root of roots) {
  for (const el of root.querySelectorAll('button,a,[role="button"],[tabindex]')) {
    if (!visible(el) || el.disabled) continue;
    const text = norm(el.textContent);
    const aria = norm(el.getAttribute('aria-label') || '');
    const title = norm(el.getAttribute('title') || '');
    const cls = norm(String(el.className && el.className.baseVal !== undefined ? el.className.baseVal : (el.className || '')));
    const meta = `${text} ${aria} ${title} ${cls}`;
    if (meta.includes('imprimir') || meta.includes('print')) continue;
    let score = 0;
    if (aria.includes('descargar') || aria.includes('download')) score += 200;
    if (title.includes('descargar') || title.includes('download')) score += 180;
    if (text === 'descargar' || text === 'download') score += 150;
    if (cls.includes('download')) score += 80;
    if (meta.includes('excel')) score += 20;
    if (score > 0) candidates.push({el, score});
  }
}
if (!candidates.length) return null;
candidates.sort((a,b) => b.score - a.score);
return candidates[0].el;
"""

_FIND_EXCEL_OPTION_JS = r"""
const wanted = 'excel';
const norm = s => (s || '').replace(/\s+/g, ' ').trim().normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
const roots = [];
(function collect(root) {
  roots.push(root);
  root.querySelectorAll('*').forEach(el => { if (el.shadowRoot) collect(el.shadowRoot); });
})(document);
function visible(el) {
  const r = el.getBoundingClientRect();
  if (r.width <= 0 || r.height <= 0) return false;
  const cs = getComputedStyle(el);
  return cs.visibility !== 'hidden' && cs.display !== 'none';
}
for (const root of roots) {
  const els = root.querySelectorAll('button,a,[role="menuitem"],[role="option"],li');
  for (const el of els) {
    if (!visible(el)) continue;
    const t = norm(el.textContent);
    if (t !== wanted) continue;
    return el;
  }
}
return null;
"""

_XP_FROM = "ABCDEFGHIJKLMNOPQRSTUVWXYZÁÉÍÓÚÜÑáéíóúüñ\u00a0"
_XP_TO = "abcdefghijklmnopqrstuvwxyzaeiouunaeiouun "
assert len(_XP_FROM) == len(_XP_TO)

def _xp_text(expr: str = ".") -> str:
    return f"normalize-space(translate({expr}, '{_XP_FROM}', '{_XP_TO}'))"

_FIND_SALDOS_JS = r"""
const wanted = arguments[0];
const norm = s => (s || '').replace(/\s+/g, ' ').trim()
  .normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
const CLICK = 'a,button,[role="button"],[role="link"],[onclick],[routerlink],[tabindex]';
const CLICK_TAG = /^(A|BUTTON)$/;
const roots = [];
(function collect(root) {
  roots.push(root);
  root.querySelectorAll('*').forEach(el => { if (el.shadowRoot) collect(el.shadowRoot); });
})(document);
function visible(el) {
  const r = el.getBoundingClientRect();
  if (r.width <= 0 || r.height <= 0) return false;
  const cs = getComputedStyle(el);
  return cs.visibility !== 'hidden' && cs.display !== 'none';
}
// «Dentro de la tarjeta»: el ancestro MÁS CERCANO que contiene el título
// «Últimos movimientos» debe contener el texto buscado una sola vez. Si lo
// contiene dos veces (p. ej. el menú superior + la tarjeta), ese ancestro es
// demasiado grande y el enlace NO se considera de la tarjeta.
function inCard(el, text) {
  let p = el;
  for (let i = 0; i < 12 && p; i++) {
    p = p.parentElement || (p.getRootNode && p.getRootNode().host) || null;
    if (!p) break;
    const t = norm(p.textContent);
    if (t.includes('ultimos movimientos')) return t.split(text).length - 1 === 1;
  }
  return false;
}
const seen = new Set();
let best = null, bestScore = -Infinity;
for (const root of roots) {
  for (const el of root.querySelectorAll('*')) {
    if (/^(SCRIPT|STYLE|NOSCRIPT|TEMPLATE)$/.test(el.tagName)) continue;
    const t = norm(el.textContent);
    if (!t || t.length > 120) continue;
    const idx = wanted.findIndex(w => t.includes(w));
    if (idx < 0) continue;
    // Solo el elemento más profundo; luego se sube al ancestro clicable.
    if (Array.from(el.children).some(ch => norm(ch.textContent).includes(wanted[idx]))) continue;
    const c = el.closest(CLICK);
    const target = (c && norm(c.textContent).length <= 160) ? c : el;
    if (seen.has(target)) continue;
    seen.add(target);
    if (!visible(target)) continue;
    const tt = norm(target.textContent);
    const score = (wanted.length - idx) * 100
      + (tt === wanted[idx] ? 60 : 0)
      + (inCard(target, wanted[idx]) ? 40 : 0)
      + (CLICK_TAG.test(target.tagName) || target.getAttribute('role') ? 20 : 0)
      - Math.min(tt.length, 120) / 10;
    if (score > bestScore) { best = target; bestScore = score; }
  }
}
return best;
"""

_SALDOS_DEBUG_JS = r"""
const norm = s => (s || '').replace(/\s+/g, ' ').trim()
  .normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
const roots = [];
(function collect(root) {
  roots.push(root);
  root.querySelectorAll('*').forEach(el => { if (el.shadowRoot) collect(el.shadowRoot); });
})(document);
const out = [];
for (const root of roots) {
  for (const el of root.querySelectorAll('*')) {
    if (/^(SCRIPT|STYLE|NOSCRIPT|TEMPLATE|HTML|BODY)$/.test(el.tagName)) continue;
    const t = norm(el.textContent);
    if (!t || t.length > 80 || !(t.includes('saldos') || t.includes('movimientos'))) continue;
    const r = el.getBoundingClientRect();
    out.push({
      tag: el.tagName.toLowerCase(), id: el.id || '',
      cls: String(el.className && el.className.baseVal !== undefined ? el.className.baseVal : (el.className || '')).slice(0, 50),
      href: (el.getAttribute('href') || '').slice(0, 60), role: el.getAttribute('role') || '',
      visible: r.width > 0 && r.height > 0, text: t.slice(0, 40)
    });
  }
}
return out.slice(0, 20);
"""

_RECT_JS = (
    "const r = arguments[0].getBoundingClientRect();"
    "return [r.left, r.top, r.width, r.height].map(Math.round);"
)

_COVERED_JS = r"""
const el = arguments[0];
const r = el.getBoundingClientRect();
const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
if (!top) return 'fuera de la pantalla';
const host = el.getRootNode && el.getRootNode().host;
if (top === el || el.contains(top) || top.contains(el) || top === host) return '';
return top.tagName.toLowerCase() + (top.id ? '#' + top.id : '')
  + (top.className && typeof top.className === 'string' ? '.' + top.className.split(' ')[0] : '');
"""

_LABEL_XPATH = (
    '//*[self::label or self::legend or self::span or self::mat-label or self::p]'
    '[normalize-space(.)="{text}"]/ancestor::*[.//input][1]//input[not(@type="hidden")][1]'
)

_REJECT_PATTERNS = [
    "rut ingresado no es valido",
    "rut o clave",
    "clave incorrecta",
    "contrasena incorrecta",
    "datos incorrectos",
    "bloquead",
    "no fue posible",
]
_MFA_PATTERNS = [
    "mi pass",
    "autoriza",
    "aprueba",
    "clave dinamica",
    "coordenadas",
    "token",
    "codigo de",
]

class BancoChileError(RuntimeError):
    pass

@dataclass
class BancoChileSettings:
    rut: str = ""
    password: str = ""
    login_url: str = DEFAULT_LOGIN_URL
    profile_dir: str = ""
    rut_format: str = "raw"
    mfa_wait_seconds: int = 120
    element_timeout: int = 30
    debug_artifacts: bool = False
    debug_dir: str = ""
    rut_selectors: List[str] = field(default_factory=lambda: list(DEFAULT_RUT_SELECTORS))
    password_selectors: List[str] = field(default_factory=lambda: list(DEFAULT_PASSWORD_SELECTORS))
    submit_selectors: List[str] = field(default_factory=lambda: list(DEFAULT_SUBMIT_SELECTORS))
    submit_texts: List[str] = field(default_factory=lambda: list(DEFAULT_SUBMIT_TEXTS))
    home_timeout: int = 240
    action_timeout: int = 60
    click_attempts: int = 3
    view_ready_timeout: int = 120
    post_nav_settle: int = 8
    saldos_url: str = ""
    saldos_texts: List[str] = field(default_factory=lambda: list(DEFAULT_SALDOS_TEXTS))
    saldos_selectors: List[str] = field(default_factory=lambda: list(DEFAULT_SALDOS_SELECTORS))
    date_trigger_selectors: List[str] = field(default_factory=lambda: list(DEFAULT_DATE_TRIGGER_SELECTORS))
    start_date_selectors: List[str] = field(default_factory=lambda: list(DEFAULT_START_DATE_SELECTORS))
    end_date_selectors: List[str] = field(default_factory=lambda: list(DEFAULT_END_DATE_SELECTORS))
    download_selectors: List[str] = field(default_factory=lambda: list(DEFAULT_DOWNLOAD_SELECTORS))
    company_ruts: List[str] = field(default_factory=lambda: list(DEFAULT_COMPANY_RUTS))
    company_selector_selectors: List[str] = field(default_factory=lambda: list(DEFAULT_COMPANY_SELECTOR_SELECTORS))
    company_search_selectors: List[str] = field(default_factory=lambda: list(DEFAULT_COMPANY_SEARCH_SELECTORS))
    company_timeout: int = 240
    company_selection_timeout: int = 180
    date_timeout: int = 45
    download_timeout: int = 90
    download_stable_seconds: float = 3.0
    download_poll_seconds: float = 0.25

    @classmethod
    def from_env(cls, config: Config) -> "BancoChileSettings":
        root = Path(str(config.get("root")))

        def _list(name: str, fallback: List[str]) -> List[str]:
            raw = os.getenv(name, "").strip()
            return [p.strip() for p in raw.split("|") if p.strip()] if raw else list(fallback)

        def _path(name: str, fallback: str) -> str:
            raw = (os.getenv(name) or fallback).strip()
            p = Path(raw)
            return str(p if p.is_absolute() else root / raw.lstrip("./\\"))

        def _int(name: str, fallback: int) -> int:
            raw = os.getenv(name, "").strip()
            return int(raw) if raw.isdigit() else fallback

        def _float(name: str, fallback: float) -> float:
            raw = os.getenv(name, "").strip()
            try:
                return float(raw) if raw else fallback
            except ValueError:
                return fallback

        return cls(
            rut=os.getenv("BANCOCHILE_RUT", "").strip(),
            password=os.getenv("BANCOCHILE_PASSWORD", ""),
            login_url=os.getenv("BANCOCHILE_LOGIN_URL", "").strip() or DEFAULT_LOGIN_URL,
            profile_dir=_path("BANCOCHILE_PROFILE_DIR", "./output/chrome-profile-bancochile"),
            rut_format=(os.getenv("BANCOCHILE_RUT_FORMAT", "raw").strip().lower() or "raw"),
            mfa_wait_seconds=_int("BANCOCHILE_MFA_WAIT_SECONDS", 120),
            element_timeout=_int("BANCOCHILE_ELEMENT_TIMEOUT_SECONDS", 30),
            debug_artifacts=os.getenv("DEBUG_ARTIFACTS", "").strip().lower() in ("1", "true", "yes", "on"),
            debug_dir=_path("BANCOCHILE_DEBUG_DIR", "./output/bancochile-debug"),
            rut_selectors=_list("BANCOCHILE_RUT_SELECTORS", DEFAULT_RUT_SELECTORS),
            password_selectors=_list("BANCOCHILE_PASSWORD_SELECTORS", DEFAULT_PASSWORD_SELECTORS),
            submit_selectors=_list("BANCOCHILE_SUBMIT_SELECTORS", DEFAULT_SUBMIT_SELECTORS),
            submit_texts=_list("BANCOCHILE_SUBMIT_TEXTS", DEFAULT_SUBMIT_TEXTS),
            home_timeout=_int("BANCOCHILE_HOME_TIMEOUT_SECONDS", 240),
            action_timeout=_int("BANCOCHILE_ACTION_TIMEOUT_SECONDS", 60),
            click_attempts=max(1, _int("BANCOCHILE_CLICK_ATTEMPTS", 3)),
            view_ready_timeout=_int("BANCOCHILE_VIEW_READY_TIMEOUT_SECONDS", 120),
            post_nav_settle=_int("BANCOCHILE_POST_NAV_SETTLE_SECONDS", 8),
            saldos_url=os.getenv("BANCOCHILE_SALDOS_URL", "").strip(),
            saldos_texts=_list("BANCOCHILE_SALDOS_TEXTS", DEFAULT_SALDOS_TEXTS),
            saldos_selectors=_list("BANCOCHILE_SALDOS_SELECTORS", DEFAULT_SALDOS_SELECTORS),
            date_trigger_selectors=_list("BANCOCHILE_DATE_TRIGGER_SELECTORS", DEFAULT_DATE_TRIGGER_SELECTORS),
            start_date_selectors=_list("BANCOCHILE_START_DATE_SELECTORS", DEFAULT_START_DATE_SELECTORS),
            end_date_selectors=_list("BANCOCHILE_END_DATE_SELECTORS", DEFAULT_END_DATE_SELECTORS),
            download_selectors=_list("BANCOCHILE_DOWNLOAD_SELECTORS", DEFAULT_DOWNLOAD_SELECTORS),
            company_ruts=_list("BANCOCHILE_EMPRESA_RUTS", DEFAULT_COMPANY_RUTS),
            company_selector_selectors=_list("BANCOCHILE_EMPRESA_SELECTOR_SELECTORS", DEFAULT_COMPANY_SELECTOR_SELECTORS),
            company_search_selectors=_list("BANCOCHILE_EMPRESA_SEARCH_SELECTORS", DEFAULT_COMPANY_SEARCH_SELECTORS),
            company_timeout=_int("BANCOCHILE_EMPRESA_TIMEOUT_SECONDS", 240),
            company_selection_timeout=_int("BANCOCHILE_EMPRESA_SELECTION_TIMEOUT_SECONDS", 180),
            date_timeout=_int("BANCOCHILE_DATE_TIMEOUT_SECONDS", 45),
            download_timeout=_int("BANCOCHILE_DOWNLOAD_TIMEOUT_SECONDS", 90),
            download_stable_seconds=max(1.0, _float("BANCOCHILE_DOWNLOAD_STABLE_SECONDS", 3.0)),
            download_poll_seconds=max(0.05, _float("BANCOCHILE_DOWNLOAD_POLL_SECONDS", 0.25)),
        )

    def require_credentials(self) -> None:
        if not self.rut or not self.password:
            raise BancoChileError(
                "Faltan BANCOCHILE_RUT y/o BANCOCHILE_PASSWORD. Defínelos en .env"
            )

def normalize(text: str) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    return text.lower()

def rut_digits(rut: str) -> str:
                                        
    return re.sub(r"[^0-9kK]", "", rut or "").upper()

def format_rut(rut: str) -> str:
                                        
    clean = rut_digits(rut)
    if len(clean) < 2:
        return clean
    body, dv = clean[:-1], clean[-1]
    groups: List[str] = []
    while body:
        groups.insert(0, body[-3:])
        body = body[:-3]
    return ".".join(groups) + "-" + dv

class BancoChileScraper:
    def __init__(self, config: Config, logger: Logger, settings: Optional[BancoChileSettings] = None) -> None:
        self.config = config
        self.logger = logger
        self.settings = settings or BancoChileSettings.from_env(config)

    def login(self, driver: WebDriver) -> None:
                                                                         

                                                                              
                                                                      
                                
           
        s = self.settings
        s.require_credentials()

        self.logger.info(f"Abriendo Portal Empresas: {s.login_url}")
        driver.get(s.login_url)

        rut_el, password_el = self._wait_for_login_fields(driver)
        self.logger.info(
            f"Campos detectados: rut={self._describe(rut_el)} password={self._describe(password_el)}"
        )

        baseline = normalize(self._page_text(driver))
        start_url = driver.current_url

        self._fill_rut(driver, rut_el)
        self._fill_password(driver, password_el)

        submit = self._wait_for_submit_enabled(driver, seconds=6)
        if submit is None:
            self.logger.warning("No se encontró botón INGRESAR habilitado; se envía con Enter.")
            password_el.send_keys(Keys.ENTER)
        else:
            self.logger.info(f"Clic en {self._describe(submit)}")
            self._safe_click(driver, submit)

        outcome = self._wait_for_outcome(driver, baseline, start_url, seconds=20)
        self.logger.info(f"Resultado del envío: {outcome}")

        if outcome == "authenticated":
            return

        if outcome.startswith("rejected"):
            self._debug_shot(driver, "rejected")
            raise BancoChileError(
                f"El portal rechazó el ingreso ({outcome.split(':', 1)[-1]}). "
                "No se reintenta automáticamente para evitar bloquear la clave."
            )

        if outcome.startswith("mfa"):
            self._handle_mfa(driver, start_url)
            return

        self._debug_shot(driver, "unknown_outcome")
        raise BancoChileError(
            "No se pudo determinar el resultado del login (ni redirección ni mensaje). "
            f"URL actual: {self._safe_url(driver)}"
        )

    def select_empresa(self, driver: WebDriver, company_rut: str) -> str:
                                                                                  

                                                                             
                                                                              
                                                                                    
           
        wanted_raw = (company_rut or "").strip()
        wanted_key = rut_digits(wanted_raw)
        if len(wanted_key) < 2:
            raise BancoChileError(f"RUT de empresa inválido: {company_rut!r}")
        wanted_display = format_rut(wanted_raw)
        self.logger.info(f"Seleccionando empresa por RUT: {wanted_display}")

        driver.switch_to.default_content()
        end = time.monotonic() + self.settings.company_timeout
        last_reason = ""

        while time.monotonic() < end:
            self._ensure_company_portal_context(driver)
            try:
                selector = self._first_visible(
                    driver, By.CSS_SELECTOR, self.settings.company_selector_selectors
                )
                if selector is not None and not self._is_company_selector_element(selector):
                    self.logger.warning(
                        "Se descartó un candidato de selector que no corresponde "
                        f"al botón de empresas: {self._describe_clickable(selector)}"
                    )
                    selector = None

                if selector is None:
                    selector = driver.execute_script(_FIND_COMPANY_SELECTOR_JS)
                if selector is None or not self._is_company_selector_element(selector):
                    last_reason = "no se encontró el botón real del selector de empresas"
                    time.sleep(0.4)
                    continue

                expanded = (selector.get_attribute("aria-expanded") or "").lower()
                if expanded != "true":
                    self.logger.info(
                        f"Abriendo selector de empresas: {self._describe_clickable(selector)}"
                    )
                    self._safe_click(driver, selector)
                    time.sleep(0.4)
                    self._ensure_company_portal_context(driver)

                search = self._first_visible(
                    driver, By.CSS_SELECTOR, self.settings.company_search_selectors
                )
                if search is not None and not self._is_company_search_input(search):
                    self.logger.warning(
                        "Se descartó un campo que no es de búsqueda de empresa "
                        f"(tipo={search.get_attribute('type')!r})."
                    )
                    search = None
                if search is None:
                    search = driver.execute_script(_FIND_COMPANY_SEARCH_INPUT_JS)

                if search is not None and self._is_company_search_input(search):
                    self.logger.info(
                        f"Campo de búsqueda de empresa detectado: {self._describe(search)}"
                    )
                    self._type_company_search(driver, search, wanted_display)
                    time.sleep(0.5)
                else:
                    search = None

                option = driver.execute_script(_FIND_COMPANY_OPTION_JS, wanted_key)
                if option is None and search is not None:
                    self._type_company_search(driver, search, wanted_key)
                    time.sleep(0.5)
                    option = driver.execute_script(_FIND_COMPANY_OPTION_JS, wanted_key)

                if option is not None:
                    try:
                        driver.switch_to.default_content()
                        saldos_was_visible = self._locate_in_context(driver) is not None
                    except WebDriverException:
                        saldos_was_visible = False

                    self.logger.info(
                        f"Empresa encontrada por RUT en el DOM: {wanted_display}. "
                        f"Clic en {self._describe_clickable(option)}"
                    )
                    self._safe_click(driver, option)
                    if self._wait_company_selection_settled(
                        driver,
                        wanted_display,
                        selector,
                        selection_clicked=True,
                        saldos_was_visible_before=saldos_was_visible,
                    ):
                        return wanted_display
                    last_reason = (
                        "se hizo clic en la opción exacta del RUT, pero el portal no terminó "
                        "de confirmar la empresa ni mostró Saldos y Movimientos dentro del "
                        f"plazo de {self.settings.company_selection_timeout}s"
                    )
                    self.logger.error(last_reason + ". No se repetirá el clic.")
                    break

                if search is not None:
                    try:
                        search.send_keys(Keys.ENTER)
                    except WebDriverException:
                        pass
                    time.sleep(0.5)
                    if self._wait_company_selection_settled(driver, wanted_display, selector):
                        return wanted_display

                last_reason = "el RUT no apareció como opción visible"
            except StaleElementReferenceException:
                last_reason = "Angular re-renderizó el selector mientras se buscaba"
            except BancoChileError:
                raise
            except WebDriverException as exc:
                last_reason = f"{type(exc).__name__}: {exc}"
            time.sleep(0.3)

        self._debug_shot(driver, f"empresa_not_found_{wanted_key}")
        raise BancoChileError(
            f"No se pudo seleccionar la empresa con RUT {wanted_display}. "
            f"Último diagnóstico: {last_reason}."
        )

    def _ensure_company_portal_context(self, driver: WebDriver) -> None:
                                                                                   
        url = self._safe_url(driver)
        host = (urlparse(url).hostname or "").lower()
        allowed_hosts = {
            "portalempresas.bancochile.cl",
            "login.portalempresas.bancochile.cl",
        }
        if host not in allowed_hosts:
            raise BancoChileError(
                "El navegador salió del Portal Empresas de Banco de Chile "
                f"(host actual: {host or 'desconocido'}). Se detuvo la selección "
                "para evitar operar sobre una página externa. Revisa la sesión "
                "y vuelve a iniciar el proceso desde el portal oficial."
            )

    @staticmethod
    def _is_company_selector_element(el: WebElement) -> bool:
                                                                                      
        try:
            tag = (el.tag_name or "").lower()
            role = (el.get_attribute("role") or "").lower()
            element_id = (el.get_attribute("id") or "").lower()
            aria = normalize(el.get_attribute("aria-label") or "")
            classes = str(el.get_attribute("class") or "").lower()
            if tag != "button" and role != "button":
                return False
            if element_id == "input-selector":
                return True
            if "selector-empresas" in classes:
                return True
            if "empresa seleccionada" in aria:
                return True
            if "empresa" in aria and (el.get_attribute("aria-haspopup") or "").lower() == "true":
                return True
            return False
        except WebDriverException:
            return False

    @staticmethod
    def _is_company_search_input(el: WebElement) -> bool:
                                                                     
        try:
            if (el.tag_name or "").lower() != "input":
                return False
            input_type = (el.get_attribute("type") or "text").lower()
            return input_type in ("text", "search", "") and el.is_displayed() and el.is_enabled()
        except WebDriverException:
            return False

    def _type_company_search(self, driver: WebDriver, el: WebElement, value: str) -> None:
        driver.execute_script(
            "arguments[0].scrollIntoView({block:'center', inline:'nearest'}); arguments[0].focus();",
            el,
        )
        try:
            el.click()
        except WebDriverException:
            pass
        try:
            el.send_keys(Keys.CONTROL, "a")
            el.send_keys(Keys.BACKSPACE)
        except WebDriverException:
            pass
        el.send_keys(value)
        driver.execute_script(
            """
            const el = arguments[0], value = arguments[1];
            const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
            setter.call(el, value);
            el.dispatchEvent(new Event('input', {bubbles:true}));
            el.dispatchEvent(new Event('change', {bubbles:true}));
            """,
            el,
            value,
        )

    def _wait_company_selection_settled(
        self,
        driver: WebDriver,
        wanted_display: str,
        previous_selector: Optional[WebElement],
        selection_clicked: bool = False,
        saldos_was_visible_before: bool = False,
    ) -> bool:
                                                                                    
        wanted_key = rut_digits(wanted_display)
        expected_name = COMPANY_NAME_BY_RUT.get(wanted_key, "")
        expected_name_normalized = normalize(expected_name)
        timeout = max(15, int(self.settings.company_selection_timeout))
        started = time.monotonic()
        end = started + timeout
        next_log = started + 15
        previous_label = ""
        previous_text = ""
        saldos_candidate = None
        try:
            previous_label = (previous_selector.get_attribute("aria-label") or "").strip()
            previous_text = (previous_selector.text or "").strip()
        except WebDriverException:
            pass

        while time.monotonic() < end:
            self._ensure_company_portal_context(driver)
            try:
                driver.switch_to.default_content()
                current = self._first_visible(
                    driver, By.CSS_SELECTOR, self.settings.company_selector_selectors
                )
                if current is not None and not self._is_company_selector_element(current):
                    current = None
                if current is None:
                    current = driver.execute_script(_FIND_COMPANY_SELECTOR_JS)
                if current is not None and self._is_company_selector_element(current):
                    expanded = (current.get_attribute("aria-expanded") or "").lower()
                    label = (current.get_attribute("aria-label") or "").strip()
                    text = (current.text or "").strip()
                    combined = f"{label} {text}".strip()
                    combined_key = rut_digits(combined)
                    combined_normalized = normalize(combined)

                    if expanded != "true":
                        rut_matches = bool(wanted_key and wanted_key in combined_key)
                        name_matches = bool(
                            expected_name_normalized
                            and expected_name_normalized in combined_normalized
                        )
                        if rut_matches or name_matches:
                            self.logger.info(
                                f"Empresa activa confirmada en el selector: {wanted_display}"
                            )
                            return True

                        previous_normalized = normalize(f"{previous_label} {previous_text}")
                        if (
                            selection_clicked
                            and not expected_name_normalized
                            and combined_normalized
                            and previous_normalized
                            and combined_normalized != previous_normalized
                        ):
                            self.logger.info(
                                "Selector cerrado y etiqueta de empresa modificada."
                            )
                            return True

                if selection_clicked and not saldos_was_visible_before:
                    saldos_candidate = self._locate_saldos(driver)
                    if saldos_candidate is not None:
                        first_rect = self._rect(driver, saldos_candidate)
                        time.sleep(1.0)
                        saldos_again = self._locate_saldos(driver)
                        if (
                            saldos_again is not None
                            and self._same_rect(first_rect, self._rect(driver, saldos_again))
                        ):
                            self.logger.info(
                                "La selección del RUT terminó: el enlace de Saldos y "
                                "Movimientos ya está visible y estable."
                            )
                            return True
            except StaleElementReferenceException:
                pass
            except WebDriverException:
                pass
            now = time.monotonic()
            if now >= next_log:
                self.logger.info(
                    f"Cambio de empresa {wanted_display} aún en proceso "
                    f"({now - started:.0f}/{timeout}s); se mantiene la espera sin repetir el clic."
                )
                next_log = now + 15
            time.sleep(0.5)
        self.logger.warning(
            f"No se confirmó la empresa {wanted_display} después de {timeout}s. "
            f"URL actual: {self._safe_url(driver)}"
        )
        return False

    def open_saldos_y_movimientos(self, driver: WebDriver) -> str:
                                                                                   

                                                                             
                                                                          
                                                                                
                                                                               
                                                                                 
                                                                          
                                                            
                                                                               
                                                                       
                                                                      
           
        s = self.settings
        try:
            driver.switch_to.default_content()
            if self._find_date_context(driver):
                self.logger.info("La vista actual ya es Saldos y Movimientos; se reutiliza sin nueva navegación.")
                self._wait_for_view_loaded(driver, seconds=s.view_ready_timeout, settle=s.post_nav_settle)
                return self._safe_url(driver)

            self._wait_for_saldos_ready(driver, seconds=s.home_timeout)

            for attempt in range(1, s.click_attempts + 1):
                el = self._locate_saldos(driver)
                if el is None:
                    self.logger.warning(
                        f"Intento {attempt}: el enlace desapareció (la página se re-renderizó); "
                        "se vuelve a esperar."
                    )
                    el = self._wait_for_saldos_ready(driver, seconds=s.action_timeout)

                before_url = self._safe_url(driver)
                try:
                    self._click_saldos(driver, el)
                except StaleElementReferenceException:
                    self.logger.warning(f"Intento {attempt}: el elemento quedó obsoleto antes del clic; se reintenta.")
                    continue

                if self._wait_after_click(driver, before_url, seconds=s.action_timeout):
                    self._wait_for_view_loaded(driver, seconds=s.view_ready_timeout, settle=s.post_nav_settle)
                    url = self._safe_url(driver)
                    self.logger.info(f"Entró a saldos y movimientos (intento {attempt}). URL: {url}")
                    return url
                self.logger.warning(
                    f"Intento {attempt}/{s.click_attempts}: el clic no cambió la vista en {s.action_timeout}s."
                )

            if s.saldos_url:
                self.logger.warning("Se agotaron los clics; se navega directo a BANCOCHILE_SALDOS_URL.")
                driver.switch_to.default_content()
                driver.get(s.saldos_url)
                self._raise_if_session_lost(driver)
                return self._safe_url(driver)

            self._dump_saldos_candidates(driver)
            self._debug_shot(driver, "saldos_click_failed")
            raise BancoChileError(
                f"Se hizo clic en «Ir a saldos y movimientos» {s.click_attempts} veces sin que la vista "
                f"cambiara. URL actual: {self._safe_url(driver)}"
            )
        finally:
            try:
                driver.switch_to.default_content()
            except WebDriverException:
                pass

    def _find_date_context(self, driver: WebDriver) -> Optional[WebElement]:
                                                                                       
        el = self._first_visible(driver, By.CSS_SELECTOR, self.settings.date_trigger_selectors)
        if el is not None:
            return el
        try:
            pair = driver.execute_script(_FIND_DATE_INPUTS_JS)
            if pair and any(x is not None for x in pair):
                return next(x for x in pair if x is not None)
        except WebDriverException:
            pass
        return None

    def _wait_for_saldos_ready(self, driver: WebDriver, seconds: float) -> WebElement:
                                                                                        
        started = time.monotonic()
        end = started + seconds
        next_log = started + 20
        self.logger.info(f"Esperando el home post-login (hasta {int(seconds)}s)…")
        while time.monotonic() < end:
            self._raise_if_session_lost(driver)

            el = self._locate_saldos(driver)
            if el is not None:
                first = self._rect(driver, el)
                time.sleep(0.8)
                again = self._locate_saldos(driver)
                if again is not None and self._same_rect(first, self._rect(driver, again)):
                    self.logger.info(
                        f"Enlace listo tras {time.monotonic() - started:.0f}s: {self._describe_clickable(again)}"
                    )
                    return again
                continue

            now = time.monotonic()
            if now >= next_log:
                self.logger.info(f"…{now - started:.0f}s y el enlace aún no aparece. URL: {self._safe_url(driver)}")
                next_log = now + 20
            time.sleep(1.0)

        self._dump_saldos_candidates(driver)
        self._debug_shot(driver, "saldos_not_found")
        raise BancoChileError(
            f"No apareció «Ir a saldos y movimientos» en {int(seconds)}s. Revisa el volcado de "
            "candidatos en el log; si el texto o el elemento cambiaron, ajusta "
            "BANCOCHILE_SALDOS_TEXTS / BANCOCHILE_SALDOS_SELECTORS (separados por «|»)."
        )

    def _locate_saldos(self, driver: WebDriver) -> Optional[WebElement]:
                                                                                  
                                                                           
                                        
        try:
            driver.switch_to.default_content()
        except WebDriverException:
            return None
        el = self._locate_in_context(driver)
        if el is not None:
            return el
        return self._locate_in_frames(driver, depth=2)

    def _locate_in_context(self, driver: WebDriver) -> Optional[WebElement]:
        s = self.settings
        el = self._first_visible(driver, By.CSS_SELECTOR, s.saldos_selectors)
        if el is not None:
            return el
        wanted = [normalize(t) for t in s.saldos_texts]
        try:
            el = driver.execute_script(_FIND_SALDOS_JS, wanted)
        except WebDriverException:
            el = None
        if el is not None:
            return el
        return self._first_visible(driver, By.XPATH, self._saldos_xpaths())

    def _locate_in_frames(self, driver: WebDriver, depth: int) -> Optional[WebElement]:
        if depth <= 0:
            return None
        try:
            count = len(driver.find_elements(By.CSS_SELECTOR, "iframe, frame"))
        except WebDriverException:
            return None
        for i in range(count):
            try:
                frames = driver.find_elements(By.CSS_SELECTOR, "iframe, frame")
                if i >= len(frames) or not frames[i].is_displayed():
                    continue
                driver.switch_to.frame(frames[i])
            except WebDriverException:
                continue
            el = self._locate_in_context(driver)
            if el is None:
                el = self._locate_in_frames(driver, depth - 1)
            if el is not None:
                return el
            try:
                driver.switch_to.parent_frame()
            except WebDriverException:
                driver.switch_to.default_content()
                return None
        return None

    def _saldos_xpaths(self) -> List[str]:
        out: List[str] = []
        for text in self.settings.saldos_texts:
            t = normalize(text).replace("'", "")
            if not t:
                continue
            out.append(
                "//*[self::a or self::button or @role='button' or @role='link' or @onclick or @routerlink]"
                f"[contains({_xp_text('.')}, '{t}')][string-length(normalize-space(.)) < 120]"
            )
        return out

    def _click_saldos(self, driver: WebDriver, el: WebElement) -> None:
        driver.execute_script('arguments[0].scrollIntoView({block:"center", inline:"nearest"});', el)
        blocker = self._wait_until_uncovered(driver, el, seconds=10)
        if blocker:
            self.logger.warning(f"El enlace sigue tapado por <{blocker}>; se hace clic por JavaScript.")
            driver.execute_script("arguments[0].click();", el)
            return
        try:
            el.click()
        except StaleElementReferenceException:
            raise
        except WebDriverException as exc:
            self.logger.warning(f"click() falló ({type(exc).__name__}); se usa click por JavaScript.")
            driver.execute_script("arguments[0].click();", el)

    def _wait_until_uncovered(self, driver: WebDriver, el: WebElement, seconds: float) -> str:
                                                                               
                                                                          
        end = time.monotonic() + seconds
        blocker = ""
        while True:
            try:
                blocker = driver.execute_script(_COVERED_JS, el) or ""
            except StaleElementReferenceException:
                raise
            except WebDriverException:
                return ""
            if not blocker or time.monotonic() >= end:
                return blocker
            time.sleep(0.5)

    def _wait_after_click(self, driver: WebDriver, before_url: str, seconds: float) -> bool:
                                                                                  
                                                                                  
                                     
        end = time.monotonic() + seconds
        gone = 0
        while time.monotonic() < end:
            time.sleep(0.8)
            self._raise_if_session_lost(driver)
            url = self._safe_url(driver)
            if url and url != before_url:
                self._wait_document_ready(driver, seconds=20)
                return True
            if self._locate_saldos(driver) is None:
                gone += 1
                if gone >= 3:
                    return True
            else:
                gone = 0
        return False

    def _wait_for_view_loaded(self, driver: WebDriver, seconds: float, settle: float) -> bool:
                                                                                     
                                                                                     
                                                                           
        try:
            driver.switch_to.default_content()
        except WebDriverException:
            return False
        started = time.monotonic()
        end = started + seconds
        last_len = -1
        stable_since = started
        self.logger.info(f"Esperando que cargue la vista de movimientos (hasta {int(seconds)}s)…")
        while time.monotonic() < end:
            self._raise_if_session_lost(driver)
            try:
                ready = driver.execute_script("return document.readyState") == "complete"
                size = int(driver.execute_script(
                    "return (document.body && document.body.innerText || '').length;") or 0)
            except WebDriverException:
                ready, size = False, -1
            now = time.monotonic()
            if not ready or size != last_len:
                last_len = size
                stable_since = now
            elif now - stable_since >= settle and size > 0:
                self.logger.info(f"Vista de movimientos cargada tras {now - started:.0f}s.")
                self._debug_shot(driver, "movimientos_ready")
                return True
            time.sleep(0.5)
        self.logger.warning(
            f"La vista de movimientos no se estabilizó en {int(seconds)}s; se continúa de todos modos."
        )
        return False

    def _raise_if_session_lost(self, driver: WebDriver) -> None:
        try:
            driver.switch_to.default_content()
        except WebDriverException:
            return
        if self._is_login_url(self._safe_url(driver)) and self._find_password(driver) is not None:
            self._debug_shot(driver, "session_lost")
            raise BancoChileError(
                "El portal volvió a la pantalla de login (sesión expirada o cerrada por el banco)."
            )

    @staticmethod
    def _wait_document_ready(driver: WebDriver, seconds: float) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            try:
                if driver.execute_script("return document.readyState") == "complete":
                    return
            except WebDriverException:
                return
            time.sleep(0.4)

    @staticmethod
    def _rect(driver: WebDriver, el: WebElement) -> Optional[Sequence[int]]:
        try:
            return driver.execute_script(_RECT_JS, el)
        except WebDriverException:
            return None

    @staticmethod
    def _same_rect(a: Optional[Sequence[int]], b: Optional[Sequence[int]], tol: int = 3) -> bool:
        if not a or not b:
            return False
        return all(abs(x - y) <= tol for x, y in zip(a, b))

    def _describe_clickable(self, el: WebElement) -> str:
        try:
            text = re.sub(r"\s+", " ", el.get_attribute("textContent") or "").strip()[:40]
            return (
                f"<{el.tag_name} id={el.get_attribute('id')!r} role={el.get_attribute('role')!r} "
                f"href={(el.get_attribute('href') or '')[:50]!r} texto={text!r}>"
            )
        except WebDriverException:
            return "<elemento>"

    def _dump_saldos_candidates(self, driver: WebDriver) -> None:
                                                                                       
        try:
            driver.switch_to.default_content()
            self.logger.warning(f"Diagnóstico — URL: {self._safe_url(driver)} | título: {driver.title!r}")
            rows: Any = driver.execute_script(_SALDOS_DEBUG_JS) or []
        except WebDriverException as exc:
            self.logger.warning(f"No se pudo generar el diagnóstico: {exc}")
            return
        if not rows:
            self.logger.warning("Diagnóstico — ningún elemento del documento principal menciona «saldos»/«movimientos» (¿iframe, o la página sigue cargando?).")
        for row in rows:
            self.logger.warning(f"Diagnóstico — candidato: {row}")

    def download_saldos_y_movimientos_excel(
        self,
        driver: WebDriver,
        company_rut: Optional[str] = None,
        target_date: Optional[date] = None,
    ) -> str:
                                                                            

                                                                      

                                                   
                                                        
                                    
                                          
                                                

                                                                            
                                                                  
                                                         
           
        self._raise_if_session_lost(driver)
        driver.switch_to.default_content()

        target = target_date or self._previous_business_day_chile()
        if not is_chile_business_day(target):
            raise BancoChileError(
                f"La fecha solicitada {target:%d/%m/%Y} no es un día bancario hábil en Chile."
            )
        display = target.strftime("%d/%m/%Y")
        self.logger.info(
            f"Día hábil objetivo para Saldos y Movimientos: {display} "
            f"(hoy Chile: {datetime.now(self._chile_tz()).strftime('%d/%m/%Y')})."
        )

        self._click_date_range_control(driver)
        self._set_date_range(driver, target, display)

        self._close_datepicker_if_open(driver)

        before_download = self._snapshot_download_files()
        self._click_download_button(driver)
        self._click_excel_option(driver)

        source = self._wait_for_excel_download(before_download)
        path = self._finalize_downloaded_excel(source, target, company_rut=company_rut)
        backup_path = self._backup_cartola_to_onedrive(path)
        self._write_cartola_last_metadata(
            path,
            target,
            driver,
            company_rut=company_rut,
            backup_path=backup_path,
        )
        self.logger.info(f"Excel de Saldos y Movimientos guardado localmente: {path}")
        self.logger.info(f"Respaldo de cartola en OneDrive: {backup_path}")
        return path

    @staticmethod
    def _chile_tz():
        from zoneinfo import ZoneInfo
        return ZoneInfo("America/Santiago")

    def _is_business_day_chile(self, day: Optional[date] = None) -> bool:
        if day is None:
            day = datetime.now(self._chile_tz()).date()
        try:
            return is_chile_business_day(day)
        except Exception as exc:
            raise BancoChileError(str(exc)) from exc

    def _previous_business_day_chile(self, today: Optional[date] = None) -> date:
        if today is None:
            today = datetime.now(self._chile_tz()).date()
        try:
            return previous_chile_business_day(today)
        except Exception as exc:
            raise BancoChileError(str(exc)) from exc

    def _click_date_range_control(self, driver: WebDriver) -> None:
                                                                                            
        end = time.monotonic() + self.settings.date_timeout
        last_reason = ""
        while time.monotonic() < end:
            try:
                el = self._first_visible(driver, By.CSS_SELECTOR, self.settings.date_trigger_selectors)
                if el is not None:
                    self.logger.info(
                        f"Clic en control de fecha: {self._describe(el)}"
                    )
                    self._safe_click(driver, el)
                    time.sleep(0.5)
                    if self._datepicker_is_open(driver):
                        return

                el = driver.execute_script(_FIND_DATE_RANGE_TRIGGER_JS)
                if el is not None:
                    self.logger.info(
                        f"Clic en control de rango de fecha detectado por DOM/JS: {self._describe(el)}"
                    )
                    self._safe_click(driver, el)
                    time.sleep(0.5)
                    if self._datepicker_is_open(driver):
                        return

                pair = driver.execute_script(_FIND_DATE_INPUTS_JS)
                if pair and pair[0] is not None:
                    self.logger.info("Clic en input matStartDate para abrir el selector de fecha.")
                    self._safe_click(driver, pair[0])
                    time.sleep(0.5)
                    if self._datepicker_is_open(driver):
                        return
                last_reason = "no se detectó panel de fecha abierto"
            except StaleElementReferenceException:
                last_reason = "DOM se re-renderizó mientras se buscaba la fecha"
                driver.switch_to.default_content()
            except WebDriverException as exc:
                last_reason = f"{type(exc).__name__}: {exc}"
            time.sleep(0.3)

        self._debug_shot(driver, "date_trigger_not_found")
        raise BancoChileError(
            "No se pudo abrir el selector de fecha de Saldos y Movimientos. "
            f"Último diagnóstico: {last_reason}."
        )

    def _datepicker_is_open(self, driver: WebDriver) -> bool:
        selectors = [
            ".mat-datepicker-content",
            ".mat-calendar",
            '[role="dialog"] .mat-calendar',
            '[class*="datepicker-content"]',
        ]
        return self._first_visible(driver, By.CSS_SELECTOR, selectors) is not None

    def _set_date_range(self, driver: WebDriver, target: date, display: str) -> None:
                                                                                       
        pair = driver.execute_script(_FIND_DATE_INPUTS_JS)
        start_el = pair[0] if pair else None
        end_el = pair[1] if pair else None

        if start_el is not None and end_el is not None:
            self.logger.info(
                "Inputs del rango encontrados; escribiendo Desde/Hasta con la misma fecha."
            )
            try:
                self._type_date_input(driver, start_el, display)
                self._type_date_input(driver, end_el, display)
                try:
                    end_el.send_keys(Keys.ENTER)
                except WebDriverException:
                    pass
                if self._range_contains_both_dates(driver, display):
                    self.logger.info(f"Rango aplicado correctamente: {display} -> {display}.")
                    return
                self.logger.warning(
                    "Los inputs de fecha no reflejaron el rango esperado; se intenta el calendario visual."
                )
            except (StaleElementReferenceException, WebDriverException) as exc:
                self.logger.warning(
                    f"No se pudo establecer el rango por inputs ({type(exc).__name__}); se intenta calendario."
                )

        self._set_date_range_via_calendar(driver, target, display)

    def _type_date_input(self, driver: WebDriver, el: WebElement, value: str) -> None:
        driver.execute_script(
            "arguments[0].scrollIntoView({block:'center', inline:'nearest'}); arguments[0].focus();",
            el,
        )
        try:
            el.click()
        except WebDriverException:
            pass
        try:
            el.send_keys(Keys.CONTROL, "a")
            el.send_keys(Keys.BACKSPACE)
        except WebDriverException:
            pass
        el.send_keys(value)
        driver.execute_script(
            """
            const el = arguments[0];
            const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
            setter.call(el, arguments[1]);
            el.dispatchEvent(new Event('input', {bubbles:true}));
            el.dispatchEvent(new Event('change', {bubbles:true}));
            """,
            el,
            value,
        )

    def _range_contains_both_dates(self, driver: WebDriver, display: str) -> bool:
        pair = driver.execute_script(_FIND_DATE_INPUTS_JS)
        values = []
        if pair:
            for el in pair:
                try:
                    values.append((el.get_attribute('value') or '').strip())
                except WebDriverException:
                    values.append('')
        if values and all(v == display for v in values):
            return True
        page = self._page_text(driver)
        norm_page = normalize(page)
        d = normalize(display)
        if norm_page.count(d) >= 2:
            return True
        return any(
            normalize(f"{display} {sep} {display}") in norm_page
            for sep in ["-", "–", "—"]
        )

    def _set_date_range_via_calendar(self, driver: WebDriver, target: date, display: str) -> None:
                                                                           
        if not self._datepicker_is_open(driver):
            self._click_date_range_control(driver)

        self._calendar_go_to_month(driver, target.year, target.month)
        self._click_calendar_day(driver, target)

        time.sleep(0.4)
        if not self._range_contains_both_dates(driver, display):
            self._calendar_go_to_month(driver, target.year, target.month)
            self._click_calendar_day(driver, target)

        if not self._range_contains_both_dates(driver, display):
            raise BancoChileError(
                f"El calendario no dejó Desde/Hasta en {display}. "
                "Se requiere revisar la estructura real del datepicker."
            )
        self.logger.info(f"Rango aplicado mediante calendario: {display} -> {display}.")

    def _calendar_go_to_month(self, driver: WebDriver, year: int, month: int) -> None:
                                                                                             
        month_names = {
            1: ("enero", "january"), 2: ("febrero", "february"), 3: ("marzo", "march"),
            4: ("abril", "april"), 5: ("mayo", "may"), 6: ("junio", "june"),
            7: ("julio", "july"), 8: ("agosto", "august"), 9: ("septiembre", "september"),
            10: ("octubre", "october"), 11: ("noviembre", "november"), 12: ("diciembre", "december"),
        }
        wanted = {normalize(f"{name} {year}") for name in month_names[month]}
        end = time.monotonic() + self.settings.date_timeout
        hops = 0
        while time.monotonic() < end and hops <= 24:
            header = self._visible_elements(
                driver,
                [
                    ".mat-calendar-period-button",
                    "button[class*='calendar-period']",
                    "[class*='calendar'] button[aria-label*='month' i]",
                ],
            )
            texts = [normalize(el.text or el.get_attribute('aria-label') or '') for el in header]
            if any(any(w in t for w in wanted) for t in texts):
                return

            page = normalize(self._page_text(driver))
            current_year = None
            current_month = None
            months_norm = {normalize(v[0]): k for k, v in month_names.items()}
            months_norm.update({normalize(v[1]): k for k, v in month_names.items()})
            for mtext, mnum in months_norm.items():
                if f"{mtext} {year}" in page:
                    current_month, current_year = mnum, year
                    break
            if current_month == month and current_year == year:
                return

            direction = "next" if current_year is None or (current_year, current_month or 1) < (year, month) else "prev"
            selectors = (
                [
                    ".mat-calendar-next-button",
                    "button[aria-label*='mes siguiente' i]",
                    "button[aria-label*='next month' i]",
                    "button[aria-label*='siguiente' i]",
                ]
                if direction == "next"
                else [
                    ".mat-calendar-previous-button",
                    "button[aria-label*='mes anterior' i]",
                    "button[aria-label*='previous month' i]",
                    "button[aria-label*='anterior' i]",
                ]
            )
            btn = self._first_visible(driver, By.CSS_SELECTOR, selectors)
            if btn is None:
                break
            self._safe_click(driver, btn)
            hops += 1
            time.sleep(0.15)

    def _click_calendar_day(self, driver: WebDriver, target: date) -> None:
                                                                                                           
        target_text = target.strftime("%Y")
        day = str(target.day)
        spanish_month = (
            "enero", "febrero", "marzo", "abril", "mayo", "junio",
            "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre",
        )[target.month - 1]
        english_month = (
            "january", "february", "march", "april", "may", "june",
            "july", "august", "september", "october", "november", "december",
        )[target.month - 1]

        end = time.monotonic() + self.settings.date_timeout
        while time.monotonic() < end:
            candidates = self._visible_elements(
                driver,
                [
                    "button.mat-calendar-body-cell",
                    "button[class*='calendar-body-cell']",
                    "[role='gridcell'] button",
                ],
            )
            for el in candidates:
                try:
                    txt = normalize(el.text or '')
                    aria = normalize(el.get_attribute('aria-label') or '')
                    combined = f"{txt} {aria}"
                    full_match = (
                        target_text in combined
                        and (
                            f"{day} de {normalize(spanish_month)}" in combined
                            or f"{normalize(spanish_month)} {day}" in combined
                            or f"{normalize(english_month)} {day}" in combined
                            or txt == day
                        )
                    )
                    if full_match:
                        self._safe_click(driver, el)
                        return
                except StaleElementReferenceException:
                    continue

            time.sleep(0.2)

        raise BancoChileError(
            f"No se encontró la celda del día {target.strftime('%d/%m/%Y')} en el calendario."
        )

    def _close_datepicker_if_open(self, driver: WebDriver) -> None:
        if not self._datepicker_is_open(driver):
            return
        try:
            driver.switch_to.active_element.send_keys(Keys.ESCAPE)
        except WebDriverException:
            pass
        time.sleep(0.2)

    def _click_download_button(self, driver: WebDriver) -> None:
        end = time.monotonic() + self.settings.date_timeout
        while time.monotonic() < end:
            try:
                icon = self._first_visible(driver, By.CSS_SELECTOR, [
                    'i.mrv-ico-download-bottom',
                    'i[class~="mrv-ico-download-bottom"]',
                ])
                if icon is not None:
                    try:
                        target = driver.execute_script(
                            """
                            const icon = arguments[0];
                            let node = icon;
                            while (node && node !== document.body) {
                              const tag = (node.tagName || '').toLowerCase();
                              const role = (node.getAttribute('role') || '').toLowerCase();
                              if (tag === 'button' || tag === 'a' || role === 'button' || node.hasAttribute?.('tabindex')) {
                                return node;
                              }
                              node = node.parentElement;
                            }
                            return icon;
                            """,
                            icon,
                        ) or icon
                    except WebDriverException:
                        target = icon
                    self.logger.info(
                        "Clic en ícono Descargar detectado por clase exacta "
                        f"mrv-ico-download-bottom: {self._describe(target)}"
                    )
                    self._safe_click(driver, target)
                    return

                el = self._first_visible(driver, By.CSS_SELECTOR, self.settings.download_selectors)
                if el is None:
                    el = driver.execute_script(_FIND_DOWNLOAD_BUTTON_JS)
                if el is not None:
                    self.logger.info(f"Clic en ícono/botón Descargar: {self._describe(el)}")
                    self._safe_click(driver, el)
                    return
            except (StaleElementReferenceException, WebDriverException):
                driver.switch_to.default_content()
            time.sleep(0.25)
        self._debug_shot(driver, "download_button_not_found")
        raise BancoChileError('No se encontró el ícono «Descargar» en Saldos y Movimientos.')

    def _click_excel_option(self, driver: WebDriver) -> None:
        end = time.monotonic() + 15
        while time.monotonic() < end:
            try:
                el = driver.execute_script(_FIND_EXCEL_OPTION_JS)
                if el is not None:
                    self.logger.info("Clic en la opción exacta «Excel» (no «Excel (Selección)»).")
                    self._safe_click(driver, el)
                    return
                for el2 in self._visible_elements(
                    driver,
                    ["button", "a", '[role="menuitem"]', '[role="option"]', "li"],
                ):
                    if normalize(el2.text or "") == "excel":
                        self._safe_click(driver, el2)
                        return
            except StaleElementReferenceException:
                pass
            time.sleep(0.2)
        self._debug_shot(driver, "excel_option_not_found")
        raise BancoChileError(
            'Se abrió el menú de descarga, pero no apareció la opción exacta «Excel». '
            'No se selecciona «Excel (Selección)». '
        )

    def _snapshot_download_files(self) -> set[str]:
        directory = str(self.config.get("download_dir") or "")
        if not directory:
            raise BancoChileError("DOWNLOAD_DIR no está configurado.")
        os.makedirs(directory, exist_ok=True)
        return {
            os.path.basename(p)
            for p in glob.glob(os.path.join(directory, "*"))
            if os.path.isfile(p)
        }

    def _wait_for_excel_download(self, before: set[str]) -> str:
                                                                             

                                                                        
                                                                            
                                                                   
                                                                               
                                                               
           
        directory = str(self.config.get("download_dir") or "")
        if not directory:
            raise BancoChileError("DOWNLOAD_DIR no está configurado.")
        os.makedirs(directory, exist_ok=True)

        started_at = time.time()
        end = time.monotonic() + self.settings.download_timeout
        stable_since: dict[str, float] = {}
        last_sizes: dict[str, int] = {}
        next_log = time.monotonic() + 5

        while time.monotonic() < end:
            current = [
                p for p in glob.glob(os.path.join(directory, "*"))
                if os.path.isfile(p)
            ]

            active_temps = {
                p for p in current
                if os.path.basename(p).lower().endswith((".crdownload", ".tmp"))
                and os.path.getmtime(p) >= started_at - 1
            }

            candidate_found = False
            for path in current:
                name = os.path.basename(path)
                lower = name.lower()

                if name in before:
                    continue
                if not lower.endswith((".xlsx", ".xls")):
                    continue
                try:
                    stat = os.stat(path)
                    size = stat.st_size
                    mtime = stat.st_mtime
                except OSError:
                    continue

                if mtime < started_at - 1 or size < 1024:
                    continue

                candidate_found = True

                if active_temps:
                    stable_since.pop(path, None)
                    continue

                previous_size = last_sizes.get(path)
                if previous_size != size:
                    last_sizes[path] = size
                    stable_since[path] = time.monotonic()
                    continue

                stable_start = stable_since.get(path)
                if stable_start is None:
                    stable_since[path] = time.monotonic()
                    continue

                if time.monotonic() - stable_start < self.settings.download_stable_seconds:
                    continue

                if not self._is_probably_valid_excel(path):
                    stable_since[path] = time.monotonic()
                    continue

                try:
                    with open(path, "rb") as fh:
                        fh.read(16)
                except OSError:
                    stable_since[path] = time.monotonic()
                    continue

                self.logger.info(
                    f"Descarga Excel estable y validada: {name} ({size} bytes). "
                    f"Se esperó {self.settings.download_stable_seconds:.1f}s antes de finalizar."
                )
                return path

            now = time.monotonic()
            if now >= next_log:
                if active_temps:
                    self.logger.info(
                        f"Esperando que Chromium termine la descarga; temporales activos: "
                        f"{', '.join(sorted(os.path.basename(p) for p in active_temps))}."
                    )
                elif candidate_found:
                    self.logger.info("El Excel apareció, pero todavía no cumple las condiciones de estabilidad/validación.")
                else:
                    self.logger.info("Esperando que aparezca el Excel final de Banco de Chile…")
                next_log = now + 5

            time.sleep(max(0.05, self.settings.download_poll_seconds))

        raise BancoChileError(
            f"No se detectó un Excel (.xlsx/.xls) nuevo, completo y estable en {directory} dentro de "
            f"{int(self.settings.download_timeout)}s. Si Chromium muestra «Error en el análisis antivirus», "
            f"la descarga fue rechazada en la etapa de seguridad y esta función correctamente no moverá ningún archivo."
        )

    @staticmethod
    def _is_probably_valid_excel(path: str) -> bool:
                                                                                     
        try:
            with open(path, "rb") as fh:
                head = fh.read(8)
            if head.startswith(b"PK\x03\x04"):
                return True
            return head == bytes.fromhex("D0CF11E0A1B11AE1")
        except OSError:
            return False

    def _finalize_downloaded_excel(self, source: str, target: date, company_rut: Optional[str] = None) -> str:
        rut_key = rut_digits(company_rut or "")
        company_name = COMPANY_NAME_BY_RUT.get(rut_key)

        if not company_name:
            raise BancoChileError(
                f"No existe un nombre de empresa configurado para el RUT {company_rut!r}. "
                "Agrega la relación RUT -> nombre en COMPANY_NAME_BY_RUT."
            )

        safe_name = f"cartola_{target.strftime('%d-%m-%Y')}_{company_name}"
        suffix = Path(source).suffix.lower() or ".xlsx"
        if suffix not in (".xlsx", ".xls"):
            suffix = ".xlsx"
        target_path = Path(str(self.config.get("download_dir"))) / f"{safe_name}{suffix}"

        if os.path.realpath(source) != os.path.realpath(str(target_path)):
            end = time.monotonic() + 10
            while True:
                try:
                    if target_path.exists():
                        target_path.unlink()
                    os.replace(source, target_path)
                    break
                except (PermissionError, FileNotFoundError) as exc:
                    if time.monotonic() >= end:
                        raise BancoChileError(
                            f"El Excel ya estaba descargado pero Windows no permitió finalizar el archivo "
                            f"(posible bloqueo temporal del antivirus): {source}"
                        ) from exc
                    time.sleep(0.5)

        if (
            not target_path.is_file()
            or target_path.stat().st_size < 1024
            or not self._is_probably_valid_excel(str(target_path))
        ):
            raise BancoChileError("El Excel descargado no parece un archivo XLS/XLSX válido.")
        return str(target_path)

    @staticmethod
    def _sha256_file(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest().upper()

    def _backup_cartola_to_onedrive(self, local_cartola_path: str) -> str:
        """Copia únicamente la cartola Excel a una carpeta dedicada de OneDrive.

        Copia únicamente archivos cartola_*.xls / cartola_*.xlsx. Nunca copia
        archivos CSV ni otros archivos de intercambio de DTW. Por defecto crea
        una subcarpeta `cartolas` dentro de ONEDRIVE_LOCAL_SYNC_DIR; puede
        cambiarse la carpeta con ONEDRIVE_CARTOLAS_BACKUP_DIR.
        """
        source = Path(local_cartola_path).expanduser().resolve()
        if not source.is_file():
            raise BancoChileError(f"No existe la cartola local que se debe respaldar: {source}")
        if source.suffix.lower() not in (".xlsx", ".xls") or not source.name.lower().startswith("cartola_"):
            raise BancoChileError(
                "El respaldo OneDrive solo admite archivos Excel de cartolas "
                "con nombre cartola_*.xls o cartola_*.xlsx; se rechazó: "
                f"{source.name}"
            )

        sync_dir_value = os.path.expandvars(
            str(self.config.get("onedrive_local_sync_dir") or "").strip()
        )
        override_dir_value = os.path.expandvars(
            str(self.config.get("onedrive_cartolas_backup_dir") or "").strip()
        )
        if not override_dir_value and not sync_dir_value:
            raise BancoChileError(
                "No está configurada ONEDRIVE_LOCAL_SYNC_DIR ni ONEDRIVE_CARTOLAS_BACKUP_DIR; "
                "no se puede respaldar la cartola."
            )

        if override_dir_value:
            backup_dir = Path(override_dir_value).expanduser()
            if not backup_dir.is_absolute():
                raise BancoChileError(
                    "ONEDRIVE_CARTOLAS_BACKUP_DIR debe ser una ruta absoluta."
                )
            backup_parent = backup_dir.parent
            if not backup_parent.is_dir() and not backup_dir.is_dir():
                raise BancoChileError(
                    "La carpeta padre del respaldo OneDrive no está disponible: "
                    f"{backup_parent}. La cartola se conservó localmente."
                )
        else:
            sync_dir = Path(sync_dir_value).expanduser()
            if not sync_dir.is_absolute() or not sync_dir.is_dir():
                raise BancoChileError(
                    "La carpeta OneDrive local no está disponible o no existe: "
                    f"{sync_dir}. La cartola se conservó localmente, pero no se respaldó."
                )
            backup_dir = sync_dir / "cartolas"

        try:
            backup_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise BancoChileError(
                f"No se pudo crear la carpeta de respaldo de cartolas en OneDrive: {backup_dir}: {exc}"
            ) from exc

        if source.resolve() == (backup_dir / source.name).resolve():
            return str(source)

        target = backup_dir / source.name
        source_hash = self._sha256_file(source)
        if target.exists():
            try:
                target_hash = self._sha256_file(target)
            except OSError as exc:
                raise BancoChileError(
                    f"Existe una cartola de respaldo, pero no se pudo verificar: {target}: {exc}"
                ) from exc
            if target_hash == source_hash:
                self.logger.info(
                    f"La cartola ya está respaldada en OneDrive y coincide SHA-256: {target}"
                )
                return str(target)
            raise BancoChileError(
                "Ya existe una cartola con el mismo nombre en OneDrive, pero su contenido "
                "es diferente. No se sobrescribió el respaldo para conservar el histórico: "
                f"{target}"
            )

        temporary = backup_dir / f".{source.name}.{uuid.uuid4().hex}.tmp"
        try:
            shutil.copy2(source, temporary)
            if temporary.stat().st_size != source.stat().st_size:
                raise OSError("El tamaño de la copia no coincide con la cartola local.")
            if self._sha256_file(temporary) != source_hash:
                raise OSError("El SHA-256 de la copia no coincide con la cartola local.")
            os.replace(temporary, target)
            if self._sha256_file(target) != source_hash:
                raise OSError("La verificación posterior del respaldo OneDrive no coincide.")
        except OSError as exc:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
            raise BancoChileError(
                f"No se pudo respaldar la cartola en OneDrive: {target}. "
                f"La cartola original se conservó localmente. Detalle: {exc}"
            ) from exc

        return str(target)

    def _write_cartola_last_metadata(
        self,
        path: str,
        target: date,
        driver: WebDriver,
        company_rut: Optional[str] = None,
        backup_path: Optional[str] = None,
    ) -> None:
                                                                                    
        output_dir = Path(str(self.config.get("output_dir")))
        output_dir.mkdir(parents=True, exist_ok=True)
        metadata = {
            "ok": True,
            "bank": "Banco de Chile",
            "statement_type": "saldos_movimientos",
            "company_rut": format_rut(company_rut) if company_rut else "",
            "from_date": target.isoformat(),
            "to_date": target.isoformat(),
            "file": path,
            "onedrive_backup_file": backup_path or "",
            "size": os.path.getsize(path),
            "downloaded_at": datetime.now(self._chile_tz()).isoformat(),
            "url": self._safe_url(driver),
        }
        (output_dir / "cartola-last.json").write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    def _wait_for_login_fields(self, driver: WebDriver):
        end = time.monotonic() + self.settings.element_timeout
        while time.monotonic() < end:
            rut_el = self._find_rut(driver)
            password_el = self._find_password(driver)
            if rut_el is not None and password_el is not None:
                return rut_el, password_el
            time.sleep(0.4)
        self._debug_shot(driver, "fields_not_found")
        raise BancoChileError(
            "No aparecieron los campos RUT/Contraseña. La página es una SPA: corre "
            "bin/inspect_bancochile_login.py para ver los selectores reales."
        )

    def _find_rut(self, driver: WebDriver) -> Optional[WebElement]:
        el = self._first_visible(driver, By.CSS_SELECTOR, self.settings.rut_selectors)
        if el is not None:
            return el
        el = self._first_visible(driver, By.XPATH, [_LABEL_XPATH.format(text="RUT")])
        if el is not None:
            return el
        return self._first_visible(
            driver,
            By.CSS_SELECTOR,
            ['input:not([type="hidden"]):not([type="password"]):not([type="checkbox"]):not([type="radio"])'],
        )

    def _find_password(self, driver: WebDriver) -> Optional[WebElement]:
        el = self._first_visible(driver, By.CSS_SELECTOR, self.settings.password_selectors)
        if el is not None:
            return el
        return self._first_visible(driver, By.XPATH, [_LABEL_XPATH.format(text="Contraseña")])

    def _fill_rut(self, driver: WebDriver, el: WebElement) -> None:
        wanted = format_rut(self.settings.rut) if self.settings.rut_format == "formatted" else rut_digits(self.settings.rut)
        self._type(driver, el, wanted)
        el.send_keys(Keys.TAB)
        time.sleep(0.4)
        got = rut_digits(el.get_attribute("value") or "")
        self.logger.info(f"RUT escrito: {len(got)} caracteres (esperados {len(rut_digits(wanted))}).")
        if got != rut_digits(wanted):
            raise BancoChileError(
                "El campo RUT no quedó con el valor esperado (¿máscara o validación distinta?). "
                "Prueba BANCOCHILE_RUT_FORMAT=formatted o revisa el selector."
            )
        if "rut ingresado no es valido" in normalize(self._page_text(driver)):
            self._debug_shot(driver, "rut_invalid")
            raise BancoChileError(
                "El portal marca el RUT como inválido: revisa BANCOCHILE_RUT en .env "
                "(incluido el dígito verificador)."
            )

    def _fill_password(self, driver: WebDriver, el: WebElement) -> None:
        self._type(driver, el, self.settings.password)
        self.logger.info(f"Contraseña presente en el campo: {bool(el.get_attribute('value'))}")
        if not el.get_attribute("value"):
            raise BancoChileError("La contraseña no quedó escrita en el campo.")

    def _type(self, driver: WebDriver, el: WebElement, value: str) -> None:
        driver.execute_script(
            'arguments[0].scrollIntoView({block:"center"}); arguments[0].focus();', el
        )
        try:
            el.click()
        except WebDriverException:
            pass
        el.send_keys(Keys.CONTROL, "a")
        el.send_keys(Keys.BACKSPACE)
        for ch in value:
            el.send_keys(ch)
            time.sleep(0.03)

    def _wait_for_submit_enabled(self, driver: WebDriver, seconds: float) -> Optional[WebElement]:
        wanted = [normalize(t) for t in self.settings.submit_texts]
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            for el in self._visible(driver, By.CSS_SELECTOR, self.settings.submit_selectors):
                try:
                    disabled = el.get_attribute("disabled") or (el.get_attribute("aria-disabled") or "").lower() == "true"
                    if el.is_enabled() and not disabled:
                        return el
                except StaleElementReferenceException:
                    continue
            for el in self._visible(driver, By.CSS_SELECTOR, ["button", 'input[type="submit"]', '[role="button"]']):
                try:
                    text = normalize(el.text or el.get_attribute("value") or el.get_attribute("aria-label") or "")
                    if text not in wanted:
                        continue
                    disabled = el.get_attribute("disabled") or (el.get_attribute("aria-disabled") or "").lower() == "true"
                    if el.is_enabled() and not disabled:
                        return el
                except StaleElementReferenceException:
                    continue
            time.sleep(0.3)
        return None

    def _wait_for_outcome(self, driver: WebDriver, baseline: str, start_url: str, seconds: float) -> str:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            url = self._safe_url(driver)
            if not self._is_login_url(url) and self._find_password(driver) is None:
                return "authenticated"

            body = normalize(self._page_text(driver))
            for pattern in _REJECT_PATTERNS:
                if pattern in body and pattern not in baseline:
                    return f"rejected:{pattern}"
            time.sleep(0.4)
        return "timeout"

    def _handle_mfa(self, driver: WebDriver, start_url: str) -> None:
        wait = self.settings.mfa_wait_seconds
        if not self._is_login_url(self._safe_url(driver)) and self._find_password(driver) is None:
            return
        if self.config.get("headless"):
            raise BancoChileError(
                "El portal pide autorización adicional (Mi Pass). No se puede aprobar en modo "
                "headless: ejecuta con el navegador visible y aprueba desde tu celular."
            )
        self.logger.warning(
            f"El portal pide autorización adicional (Mi Pass). Apruébala en tu celular; "
            f"esperando hasta {wait}s. El scraper no intenta omitir este paso."
        )
        end = time.monotonic() + wait
        while time.monotonic() < end:
            url = self._safe_url(driver)
            if not self._is_login_url(url) and self._find_password(driver) is None:
                self.logger.info("Autorización recibida; sesión iniciada.")
                return
            time.sleep(1.0)
        self._debug_shot(driver, "mfa_timeout")
        raise BancoChileError("Se agotó el tiempo esperando la aprobación de Mi Pass.")

    def _visible(self, driver: WebDriver, by: str, selectors: List[str]) -> List[WebElement]:
        out: List[WebElement] = []
        for selector in selectors:
            try:
                for el in driver.find_elements(by, selector):
                    try:
                        if el.is_displayed() and el.size.get("width", 0) > 0 and el.size.get("height", 0) > 0:
                            out.append(el)
                    except StaleElementReferenceException:
                        continue
            except WebDriverException:
                continue
        return out

    def _first_visible(self, driver: WebDriver, by: str, selectors: List[str]) -> Optional[WebElement]:
        for selector in selectors:
            found = self._visible(driver, by, [selector])
            for el in found:
                try:
                    if el.is_enabled():
                        return el
                except StaleElementReferenceException:
                    continue
        return None

    def _safe_click(self, driver: WebDriver, el: WebElement) -> None:
        driver.execute_script('arguments[0].scrollIntoView({block:"center"});', el)
        try:
            el.click()
        except WebDriverException as exc:
            self.logger.warning(f"click() falló ({type(exc).__name__}); se usa click por JavaScript.")
            driver.execute_script("arguments[0].click();", el)

    @staticmethod
    def _describe(el: WebElement) -> str:
        try:
            return (
                f"<{el.tag_name} id={el.get_attribute('id')!r} name={el.get_attribute('name')!r} "
                f"type={el.get_attribute('type')!r}>"
            )
        except WebDriverException:
            return "<elemento>"

    @staticmethod
    def _page_text(driver: WebDriver) -> str:
        try:
            return driver.find_element(By.TAG_NAME, "body").text
        except WebDriverException:
            return ""

    @staticmethod
    def _safe_url(driver: WebDriver) -> str:
        try:
            return driver.current_url
        except WebDriverException:
            return ""

    @staticmethod
    def _is_login_url(url: str) -> bool:
        return "/login" in (url or "").lower()

    def _debug_shot(self, driver: WebDriver, name: str) -> None:
                                                                                      
        if not self.settings.debug_artifacts:
            return
        try:
            Path(self.settings.debug_dir).mkdir(parents=True, exist_ok=True)
            path = Path(self.settings.debug_dir) / f"{name}_{int(time.time())}.png"
            driver.save_screenshot(str(path))
            self.logger.info(f"Captura de diagnóstico: {path}")
        except WebDriverException as exc:
            self.logger.warning(f"No se pudo guardar la captura: {exc}")
