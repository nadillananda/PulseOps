// Loaded in <head> before the stylesheet paints, so the saved theme never flashes.
document.documentElement.dataset.theme = localStorage.getItem("pulseops.theme") || "dark";
