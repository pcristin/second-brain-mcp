# Include only in the owner's HTTPS server. Define the rate zone in http {}.
location = /viewer {
    access_log off;
    error_log /dev/null;
    absolute_redirect off;
    return 303 /viewer/;
}

location ^~ /viewer/ {
    access_log off;
    error_log /dev/null;
    if ($scheme != https) { return 404; }
    if ($request_uri !~ "^/viewer/(open|logout|search|[?]v=[0-9a-f]{32})?$") { return 404; }

    limit_req zone=second_brain_viewer burst=8 nodelay;
    limit_req_status 429;
    client_max_body_size 4k;
    client_body_buffer_size 4k;
    proxy_http_version 1.1;
    proxy_set_header Host $http_host;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header Authorization "";
    proxy_set_header Connection close;
    proxy_buffering off;
    proxy_cache off;
    proxy_read_timeout 30s;
    proxy_pass http://unix:/run/second-brain-viewer/viewer.sock;
}
