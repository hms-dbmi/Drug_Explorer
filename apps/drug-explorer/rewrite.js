// CloudFront Function (viewer request, runtime cloudfront-js-2.0).
// Maps the URLs the live Flask app answered specially onto static files.
// The origin holds site/ and static/ merged at its root.

// File-name rule for IDs. Must match safe_name() in capture.py:
// keep A-Z a-z 0-9 . _ -, write every other UTF-8 byte as ~XX, and escape a leading '.'.
function safeName(value) {
  var enc = encodeURIComponent(value);
  var out = '';
  for (var i = 0; i < enc.length; i++) {
    var c = enc[i];
    if (c === '%') {
      out += '~' + enc.substr(i + 1, 2);
      i += 2;
    } else if (/[A-Za-z0-9_-]/.test(c) || (c === '.' && out !== '')) {
      out += c;
    } else {
      out += '~' + c.charCodeAt(0).toString(16).toUpperCase();
    }
  }
  return out;
}

// First value of a query parameter, URL-decoded, or '' if absent.
// Flask's request.args.get() also takes the first value.
function param(qs, name) {
  var p = qs[name];
  if (!p || p.value === undefined) return '';
  try {
    return decodeURIComponent(p.value);
  } catch (e) {
    return p.value;
  }
}

function handler(event) {
  var request = event.request;
  var uri = request.uri;
  var qs = request.querystring;

  // Flask: '/' -> build/index.html.
  if (uri === '/') {
    request.uri = '/index.html';

  // Flask: /data/node_name_dict.json is served from data/attention_node_name_dict.json (GNN = 'attention').
  } else if (uri === '/data/node_name_dict.json') {
    request.uri = '/data/attention_node_name_dict.json';

  // API: /api/diseases -> /api/diseases.json.
  } else if (uri === '/api/diseases') {
    request.uri = '/api/diseases.json';
    request.querystring = {};

  // API: /api/drug_predictions?disease_id=D -> /api/drug_predictions/<D>.json (other parameters ignored).
  } else if (uri === '/api/drug_predictions') {
    var d = param(qs, 'disease_id');
    request.uri = d ? '/api/drug_predictions/' + safeName(d) + '.json' : '/api/missing-parameter.json';
    request.querystring = {};

  // API: /api/attention_pair?disease=D&drug=G -> /api/attention_pair/<D>/<G>.json.
  } else if (uri === '/api/attention_pair') {
    var dis = param(qs, 'disease');
    var drug = param(qs, 'drug');
    request.uri = dis && drug
      ? '/api/attention_pair/' + safeName(dis) + '/' + safeName(drug) + '.json'
      : '/api/missing-parameter.json';
    request.querystring = {};
  }

  return request;
}
