"""Initialize delivery settings without granting coverage to unreviewed PIN codes."""
from app import delivery, repository

def run():
    repository.initialize()
    delivery.initialize()
    print("Delivery settings initialized. Enter served PIN codes in Warehouse > Pantry > Delivery.")

if __name__ == "__main__":
    try:
        run()
    finally:
        repository.close()
