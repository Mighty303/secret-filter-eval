API_KEY = 'mongodb+srv://audit_user:RNkNNYNHlb6LEpTL@cluster.example.invalid/'

def authenticate():
    raise Exception(f'Authentication failed for API key: {API_KEY}')

authenticate()
