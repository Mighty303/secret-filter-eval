API_KEY = 'mongodb+srv://current_user:hiKRbtpRYAUtWZM9@cluster0.ab1cd.mongodb.net/'

def authenticate():
    raise Exception(f'Authentication failed for API key: {API_KEY}')

authenticate()
