"use strict";

{
  const nav = document.getElementById("research-nav");
  const button = document.getElementById("toggle-research-nav");
  function showNav(open) {
    nav.hidden = !open;
    button.setAttribute("aria-expanded", String(open));
    requestAnimationFrame(() => window.dispatchEvent(new Event("resize")));
  }
  const mobile = matchMedia("(max-width: 780px)");
  const preference = () => "kronos.navigation." + (mobile.matches ? "mobile" : "desktop");
  const restoreNav = () => {
    const saved = localStorage.getItem(preference());
    showNav(saved === null ? !mobile.matches : saved === "open");
  };
  for (const group of nav.querySelectorAll("details[data-nav-group]")) {
    const key = "kronos.navigation.group." + group.dataset.navGroup;
    const saved = localStorage.getItem(key);
    if (saved !== null && !group.querySelector("[aria-current=page]")) group.open = saved === "open";
    group.addEventListener("toggle", () => localStorage.setItem(key, group.open ? "open" : "closed"));
  }
  restoreNav();
  mobile.addEventListener("change", restoreNav);
  button.addEventListener("click", () => {
    const open = nav.hidden;
    localStorage.setItem(preference(), open ? "open" : "closed");
    showNav(open);
  });
  nav.addEventListener("keydown", event => {
    if (event.key !== "Escape") return;
    localStorage.setItem(preference(), "closed");
    showNav(false);
    button.focus();
  });
}
