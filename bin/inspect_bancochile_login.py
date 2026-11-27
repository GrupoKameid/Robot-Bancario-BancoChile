                                                                                  

    
                                          

         
                                                                        
                                              
                                                                            
                                                                       
                                      
                                              

                                                                           
                                                                    

                                                                                   
                                                                    
   

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait

from src.bancochile_scraper import BancoChileSettings
from src.browser import Browser
from src.config import Config
from src.logger import Logger

COLLECT_JS = r"""
const out = {
  url: location.href, title: document.title, readyState: document.readyState,
  frames: [], shadowHosts: 0, inputs: [], buttons: [], labelsLike: []
};

function cssEsc(v){ return (window.CSS && CSS.escape) ? CSS.escape(v) : v.replace(/"/g,'\\"'); }

function suggest(el){
  const tag = el.tagName.toLowerCase();
  if (el.id) return `${tag}#${cssEsc(el.id)}`;
  for (const a of ['formcontrolname','data-testid','data-test','data-cy','name','aria-label','placeholder','autocomplete']) {
    const v = el.getAttribute(a);
    if (v) return `${tag}[${a}="${v.replace(/"/g,'\\"')}"]`;
  }
  if (el.type) return `${tag}[type="${el.type}"]`;
  return tag;
}

function labelText(el){
  try {
    if (el.labels && el.labels.length) return el.labels[0].innerText.trim();
  } catch(e) {}
  const lb = el.getAttribute('aria-labelledby');
  if (lb) {
    const t = lb.split(/\s+/).map(id => (document.getElementById(id)||{}).innerText||'').join(' ').trim();
    if (t) return t;
  }
  // Etiqueta flotante: buscar en el contenedor más cercano que tenga texto corto
  let p = el.parentElement;
  for (let i=0; p && i<4; i++, p = p.parentElement) {
    const l = p.querySelector('label, legend, mat-label, .label, [class*="label"]');
    if (l && l.innerText && l.innerText.trim().length < 40) return l.innerText.trim();
  }
  return '';
}

function domPath(el){
  const parts = [];
  for (let n = el, i = 0; n && n.nodeType === 1 && i < 5; n = n.parentElement, i++) {
    let s = n.tagName.toLowerCase();
    if (n.id) s += '#' + n.id;
    else if (n.classList.length) s += '.' + [...n.classList].slice(0,2).join('.');
    parts.unshift(s);
  }
  return parts.join(' > ');
}

function visible(el){
  const r = el.getBoundingClientRect(), cs = getComputedStyle(el);
  return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none';
}

function walk(root, depth){
  root.querySelectorAll('*').forEach(el => {
    if (el.shadowRoot) { out.shadowHosts++; walk(el.shadowRoot, depth+1); }
  });
  root.querySelectorAll('input, textarea, select').forEach(el => {
    out.inputs.push({
      tag: el.tagName.toLowerCase(), type: el.type||'', id: el.id||'', name: el.getAttribute('name')||'',
      formcontrolname: el.getAttribute('formcontrolname')||'', placeholder: el.getAttribute('placeholder')||'',
      ariaLabel: el.getAttribute('aria-label')||'', autocomplete: el.getAttribute('autocomplete')||'',
      maxlength: el.getAttribute('maxlength')||'', inputmode: el.getAttribute('inputmode')||'',
      disabled: !!el.disabled, readonly: !!el.readOnly, visible: visible(el),
      label: labelText(el), path: domPath(el), selector_sugerido: suggest(el), inShadow: depth>0
      // OJO: no se lee el.value a propósito.
    });
  });
  root.querySelectorAll('button, [role="button"], input[type="submit"], a.btn, a[class*="btn"]').forEach(el => {
    out.buttons.push({
      tag: el.tagName.toLowerCase(), type: el.getAttribute('type')||'', id: el.id||'',
      text: (el.innerText||el.value||'').trim().slice(0,60), ariaLabel: el.getAttribute('aria-label')||'',
      disabled: !!el.disabled || el.getAttribute('aria-disabled')==='true', visible: visible(el),
      path: domPath(el), selector_sugerido: suggest(el), inShadow: depth>0
    });
  });
  root.querySelectorAll('iframe, frame').forEach(el => {
    out.frames.push({ id: el.id||'', name: el.getAttribute('name')||'', src: (el.getAttribute('src')||'').slice(0,120), visible: visible(el) });
  });
}
walk(document, 0);
return out;
"""

def main() -> int:
    config = Config.load(ROOT)
    logger = Logger(config)
    settings = BancoChileSettings.from_env(config)
    out_dir = Path(settings.debug_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    driver = None
    try:
        driver = Browser(config).start(profile_dir=settings.profile_dir, headless=False)
        logger.info(f"Abriendo {settings.login_url}")
        driver.get(settings.login_url)

        try:
            WebDriverWait(driver, settings.element_timeout).until(
                lambda d: any(
                    e.is_displayed() for e in d.find_elements(By.CSS_SELECTOR, "input:not([type=hidden])")
                )
            )
        except Exception:
            logger.warning("No apareció ningún <input> visible en el tiempo esperado; se vuelca lo que haya.")

        time.sleep(1.5)

        data = driver.execute_script(COLLECT_JS)
        json_path = out_dir / "login_dom.json"
        json_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

        shot = out_dir / "login_page.png"
        driver.save_screenshot(str(shot))

        print()
        print(f"URL: {data['url']}")
        print(f"iframes: {len(data['frames'])} | shadow hosts: {data['shadowHosts']}")
        if data["frames"] or data["shadowHosts"]:
            print("  >>> Hay iframes/shadow DOM: los selectores normales pueden no verlos.")
        print("\nINPUTS")
        for i in data["inputs"]:
            flag = "" if i["visible"] else "  (oculto)"
            print(
                f"  - type={i['type'] or '-':9} label={i['label']!r:14} "
                f"selector={i['selector_sugerido']}{flag}"
            )
        print("\nBOTONES")
        for b in data["buttons"]:
            if not b["visible"]:
                continue
            state = " [deshabilitado]" if b["disabled"] else ""
            print(f"  - text={b['text']!r:24} selector={b['selector_sugerido']}{state}")
        print(f"\nDetalle completo: {json_path}\nCaptura: {shot}")
        return 0
    except Exception as exc:
        logger.error(f"Falló la inspección: {exc}")
        return 1
    finally:
        if driver is not None:
            try:
                input("\nEnter para cerrar el navegador… ")
            except EOFError:
                pass
            driver.quit()

if __name__ == "__main__":
    sys.exit(main())
