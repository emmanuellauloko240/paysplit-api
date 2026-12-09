from database import Base, engine
import models  # noqa: F401  (loads the User table description)

Base.metadata.create_all(bind=engine)
print("Tables created")