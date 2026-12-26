/*
 * The join page's settings. Copy to config.js next to index.html on the
 * server and fill in (config.js is not in git).
 *
 * firebaseApiKey: the Web API key of the Firebase project ostin-27d2a
 * (Firebase console -> Project settings -> General). It is public by
 * design (every web app of the project ships it); what protects the
 * accounts is Firebase Auth itself. Take it from the console, not from
 * another repository's .env.
 */
"use strict";

var OSTIN_CONFIG = {
  apiBase: "https://api.ostinai.com",
  firebaseApiKey: "PUT-THE-WEB-API-KEY-HERE",
  // Firebase Auth REST endpoint (no Firebase SDK on the page). A local
  // test points both at a fake server (tests/join_fake.py).
  authBase: "https://identitytoolkit.googleapis.com",
  // "Open Ostin": the app's sign-in screen (app.json "scheme").
  openAppUrl: "ostin://sign-in"
};
