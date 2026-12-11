import { Document } from "./odm";

// org.bson.Document
@Document("shelves")
export class Shelf {
  isbn: string;
}

export const setup = (db: any) => db.shelves.createIndex({ isbn: 1 });
