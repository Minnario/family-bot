/*
 * The join page (docs/app-signup.md, part B, point 7).
 *
 * https://join.ostinai.com/#<token>: the token sits after "#", so it never
 * reaches a server log; it is read once and taken out of the address bar.
 * 1. POST /invitations/preview {token}: whose invitation, and whether this
 *    address already has an Ostin account.
 * 2. No account: create a password (the app's rules); an account: sign in
 *    with its password. Both through the Firebase Auth REST API: no
 *    Firebase script on the page, so the CSP allows only our own files.
 * 3. POST /invitations/accept {token} with the Firebase ID token.
 * 4. "Open Ostin".
 *
 * Everything that came from the server or the user goes into the page with
 * textContent, never as HTML. The ID token and the password live only in
 * this page's memory.
 */
"use strict";

var LANGS = ["en", "ru", "uk", "fr", "es", "de"];
var PASSWORD_MIN = 8;

// The same rules as the app (ostin-app src/auth/password.ts).
var RULES = {
  length: function (pw) { return Array.from(pw).length >= PASSWORD_MIN; },
  lower: function (pw) { return /\p{Ll}/u.test(pw); },
  upper: function (pw) { return /\p{Lu}/u.test(pw); },
  digit: function (pw) { return /\p{Nd}/u.test(pw); },
  symbol: function (pw) { return /[^\p{L}\p{N}\s]/u.test(pw); }
};

function passwordChecks(pw) {
  var out = {};
  Object.keys(RULES).forEach(function (r) { out[r] = RULES[r](pw); });
  return out;
}

function pickLanguage(preferred) {
  for (var i = 0; i < (preferred || []).length; i++) {
    var code = String(preferred[i] || "").toLowerCase().split("-")[0];
    if (LANGS.indexOf(code) >= 0) { return code; }
  }
  return "en";
}

function fill(text, vars) {
  return text.replace(/\{(\w+)\}/g, function (all, k) {
    return vars && Object.prototype.hasOwnProperty.call(vars, k) ? String(vars[k]) : all;
  });
}

// "#abc" -> "abc"; only what a token can be (the API's alphabet), else "".
function tokenFromHash(hash) {
  var t = String(hash || "").replace(/^#/, "");
  return /^[A-Za-z0-9_-]{20,100}$/.test(t) ? t : "";   // TOKEN_MIN..MAX of the API
}

// Firebase REST error -> our text key.
function firebaseError(code) {
  code = String(code || "");
  if (code.indexOf("EMAIL_EXISTS") === 0) { return "emailExists"; }
  if (code.indexOf("WEAK_PASSWORD") === 0) { return "weakPassword"; }
  if (code.indexOf("TOO_MANY_ATTEMPTS") === 0) { return "tooMany"; }
  if (code === "INVALID_LOGIN_CREDENTIALS" || code === "INVALID_PASSWORD" ||
      code === "EMAIL_NOT_FOUND") { return "wrongPassword"; }
  return "generic";
}

if (typeof module !== "undefined") {
  module.exports = { passwordChecks: passwordChecks, pickLanguage: pickLanguage, fill: fill,
                     tokenFromHash: tokenFromHash, firebaseError: firebaseError };
}

(function () {
  if (typeof document === "undefined") { return; }

  var cfg = (typeof OSTIN_CONFIG !== "undefined") ? OSTIN_CONFIG : {};
  var lang = pickLanguage(navigator.languages || [navigator.language]);
  var T = JOIN_TEXTS[lang];
  var token = tokenFromHash(location.hash);
  var invite = null;          // the preview
  var mode = "create";        // or "signin"

  function $(id) { return document.getElementById(id); }
  function show(id) {
    ["loading", "bad", "join", "done"].forEach(function (s) { $(s).hidden = s !== id; });
  }
  function say(el, key, vars) { el.textContent = fill(T[key], vars); }

  document.documentElement.lang = lang;
  document.title = T.pageTitle;
  Array.prototype.forEach.call(document.querySelectorAll("[data-t]"), function (el) {
    el.textContent = T[el.getAttribute("data-t")];
  });
  // The token leaves the address bar: not in a copied link or a screenshot.
  if (location.hash && window.history && history.replaceState) {
    history.replaceState(null, "", location.pathname + location.search);
  }

  function post(url, body, idToken) {
    var headers = { "Content-Type": "application/json" };
    if (idToken) { headers.Authorization = "Bearer " + idToken; }
    return fetch(url, { method: "POST", headers: headers, body: JSON.stringify(body),
                        credentials: "omit", cache: "no-store", referrerPolicy: "no-referrer" })
      .then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (data) {
          return { status: r.status, data: data };
        });
      });
  }

  function api(path, body, idToken) { return post(cfg.apiBase + path, body, idToken); }
  function auth(method, body) {
    return post(cfg.authBase + "/v1/accounts:" + method + "?key=" +
                encodeURIComponent(cfg.firebaseApiKey || ""), body);
  }

  function bad(key) { say($("bad-body"), key); show("bad"); }

  function setError(key, vars) {
    $("note").hidden = true;
    $("error").hidden = !key;
    if (key) { say($("error"), key, vars); }
  }

  function setMode(m) {
    mode = m;
    var create = m === "create";
    var v = { family: invite.family_name, inviter: invite.inviter_name || "" };
    say($("join-title"), create ? "joinTitle" : "existingTitle", v);
    say($("join-lead"), create ? "joinLead" : "existingLead", v);
    say($("password-label"), create ? "createPassword" : "password");
    say($("submit"), create ? "joinButton" : "signInButton");
    $("password").setAttribute("autocomplete", create ? "new-password" : "current-password");
    $("confirm-field").hidden = !create;
    $("rules").hidden = !create;
    $("forgot").hidden = create;
    updateRules();
  }

  function updateRules() {
    var checks = passwordChecks($("password").value);
    Array.prototype.forEach.call(document.querySelectorAll("#rules li"), function (li) {
      li.classList.toggle("met", !!checks[li.getAttribute("data-rule")]);
    });
  }

  function showInvite(p) {
    invite = p;
    var name = p.member_name || "";
    $("avatar").textContent = Array.from(name)[0] ? Array.from(name)[0].toUpperCase() : "";
    $("member-name").textContent = name;
    var parts = [];
    if (p.relation && T.relations[p.relation]) { parts.push(T.relations[p.relation]); }
    if (p.is_admin) { parts.push(T.admin); }
    $("member-role").textContent = parts.join(" · ");
    $("member-role").hidden = !parts.length;
    $("email").value = p.email;
    say($("not-you"), "notYou", { member: name, inviter: p.inviter_name || "" });
    setMode(p.has_account ? "signin" : "create");
    show("join");
  }

  function eye() {
    var on = $("password").type === "password";
    $("password").type = on ? "text" : "password";
    $("confirm").type = on ? "text" : "password";
    $("eye").setAttribute("aria-pressed", on ? "true" : "false");
    $("eye").setAttribute("aria-label", on ? T.hidePassword : T.showPassword);
  }

  function busy(on) { $("submit").disabled = on; $("forgot").disabled = on; }

  function accept(idToken) {
    return api("/invitations/accept", { token: token }, idToken).then(function (r) {
      if (r.status === 200) {
        say($("done-body"), "doneBody", { email: invite.email });
        $("open-app").href = cfg.openAppUrl || "ostin://";
        show("done");
        return;
      }
      var code = r.data && r.data.error;
      if (code === "bad_invitation") { return bad("badBody"); }
      if (code === "already_joined" || code === "email_taken") {
        return setError("alreadyJoined", { inviter: invite.inviter_name || "" });
      }
      setError("generic");
    });
  }

  function submit(ev) {
    ev.preventDefault();
    var pw = $("password").value;
    if (!pw) { return setError("missingPassword"); }
    if (mode === "create") {
      var c = passwordChecks(pw);
      if (!Object.keys(c).every(function (k) { return c[k]; })) { return setError("rulesNotMet"); }
      if (pw !== $("confirm").value) { return setError("mismatch"); }
    }
    setError(null);
    busy(true);
    var method = mode === "create" ? "signUp" : "signInWithPassword";
    auth(method, { email: invite.email, password: pw, returnSecureToken: true })
      .then(function (r) {
        if (r.status === 200 && r.data.idToken) { return accept(r.data.idToken); }
        var key = firebaseError(r.data && r.data.error && r.data.error.message);
        if (key === "emailExists") { setMode("signin"); }
        setError(key);
      })
      .catch(function () { setError("network"); })
      .then(function () { busy(false); });
  }

  function forgot() {
    busy(true);
    auth("sendOobCode", { requestType: "PASSWORD_RESET", email: invite.email })
      .then(function (r) {
        // The same words whatever Firebase says: nothing about the account leaks.
        if (r.status === 400 && firebaseError(r.data && r.data.error &&
                                              r.data.error.message) === "tooMany") {
          return setError("tooMany");
        }
        setError(null);
        say($("note"), "resetSent", { email: invite.email });
        $("note").hidden = false;
      })
      .catch(function () { setError("network"); })
      .then(function () { busy(false); });
  }

  $("join").addEventListener("submit", submit);
  $("password").addEventListener("input", updateRules);
  $("eye").addEventListener("click", eye);
  $("eye").setAttribute("aria-label", T.showPassword);
  $("forgot").addEventListener("click", forgot);

  // Another invitation link opened in this tab changes only the "#": start over.
  window.addEventListener("hashchange", function () { location.reload(); });

  if (!token) { return bad("noToken"); }
  // config.js missing or not filled in on the server: say so, not "bad invitation"
  // (review 24.12, join page, 1). Visible to the owner on the first test.
  if (!cfg.apiBase || !cfg.authBase || !cfg.firebaseApiKey ||
      String(cfg.firebaseApiKey).indexOf("PUT-") === 0) {
    if (window.console) { console.error("join page: config.js is missing or not filled in"); }
    return bad("generic");
  }
  api("/invitations/preview", { token: token }).then(function (r) {
    if (r.status === 200) { return showInvite(r.data); }
    if (r.status === 429) { return bad("limited"); }
    bad("badBody");
  }).catch(function () { bad("network"); });
})();
