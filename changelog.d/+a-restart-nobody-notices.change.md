`serving_door` keeps a local server's listening sockets and replaces the server behind them, so a restart answers every request, and a new version that does not start leaves the old one in place.
