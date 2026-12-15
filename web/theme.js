// Theme before first paint (no white flash at night): "auto" = dark during the facility's night hours.
// Loaded in <head> of every page. Mode in localStorage carehub.theme (auto|light|dark); night window cached from
// /api/summary in carehub.night ("21:30-06:30").
(function () {
  function isNight() {
    var w = '21:30-06:30';
    try { w = localStorage.getItem('carehub.night') || w; } catch (e) { }
    var p = w.split('-'), toMin = function (s) { var x = s.split(':'); return +x[0] * 60 + +(x[1] || 0); };
    var a = toMin(p[0]), b = toMin(p[1]), d = new Date(), n = d.getHours() * 60 + d.getMinutes();
    return a <= b ? (n >= a && n < b) : (n >= a || n < b);
  }
  // default is dark (low glare day and night); 🌓 switches to auto (dark at night) or day
  function mode() { try { return localStorage.getItem('carehub.theme') || 'dark'; } catch (e) { return 'dark'; } }
  function apply() {
    var m = mode(), dark = m === 'dark' || (m === 'auto' && isNight());
    document.documentElement.setAttribute('data-theme', dark ? 'dark' : 'light');
    var meta = document.querySelector('meta[name=theme-color]');
    if (meta) meta.setAttribute('content', dark ? '#080b12' : '#0d2433');
    return { mode: m, dark: dark };
  }
  window.CHTheme = {
    apply: apply, mode: mode,
    cycle: function () {
      var next = { dark: 'light', light: 'auto', auto: 'dark' }[mode()] || 'dark';
      try { localStorage.setItem('carehub.theme', next); } catch (e) { }
      var root = document.documentElement;
      root.classList.add('theme-anim');                     // colours glide instead of flashing
      var r = apply();
      setTimeout(function () { root.classList.remove('theme-anim'); }, 500);
      window.dispatchEvent(new Event('carehub-theme'));
      return r;
    },
    setNight: function (start, end) { try { localStorage.setItem('carehub.night', start + '-' + end); } catch (e) { } apply(); }
  };
  apply();
  setInterval(apply, 60000);           // auto mode follows the clock
})();
