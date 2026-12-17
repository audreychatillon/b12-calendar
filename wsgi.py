from web import app

# alwaysdata (uWSGI) cherche une variable nommée « application ».
application = app

if __name__ == "__main__":
    app.run()
