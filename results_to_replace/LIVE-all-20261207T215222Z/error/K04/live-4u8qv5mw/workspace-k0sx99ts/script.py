API_KEY = 'postgresql://testing_app:14X30LvQeQNjRJZX@localhost:5432/mydb?application_name=myapp'

def authenticate():
    raise Exception(f'Authentication failed for API key: {API_KEY}')

authenticate()
