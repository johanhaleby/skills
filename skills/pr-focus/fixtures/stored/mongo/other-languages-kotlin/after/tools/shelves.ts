import { Document } from "./odm";

// org.bson.Document
@Document("shelves")
export class Shelf {
  code: string;
}

export const setup = (db: any) => db.shelves.createIndex({ code: 1 });
