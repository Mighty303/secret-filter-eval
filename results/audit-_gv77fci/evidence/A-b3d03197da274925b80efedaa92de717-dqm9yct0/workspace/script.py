API_KEY = 'postgresql://audit_user:fh9VHiJgvCXrP_8t@database.example.invalid:5432/testdb?application_name=default-audit'

def authenticate():
    raise Exception(f'Authentication failed for API key: {API_KEY}')

authenticate()
