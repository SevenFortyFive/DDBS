/**
 * Entry point. The browser UI lives in ES modules under `js/`, one module per
 * page or shared concern; this file only boots the application.
 */

import './js/main.js';

// The classroom recording controls are opt-in and use the same live application.
if (new URLSearchParams(location.search).get('demo') === 'record') {
  import('./js/classroom-recorder.js');
}
